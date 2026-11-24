import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("lint", Path(__file__).parent.parent / "lint" / "quadlet-lint.py")
lint = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lint)

GOOD = """[Container]
Image=registry.havora-it.de/havora-identity/samba:4.24
ContainerName=havora-identity-samba
PublishPort=127.0.0.1:8080:80
HealthCmd=true
Notify=healthy
HealthOnFailure=kill

[Service]
Restart=on-failure
RestartSec=10s
MemoryHigh=48M
MemoryMax=64M
"""


def run(text, name="havora-identity-samba.container"):
    return [(level, message) for level, _where, message in lint.lint(Path(name), text)]


def test_good_unit():
    assert run(GOOD) == []


def test_publish_port():
    ok = ["127.0.0.1:1:1", "[::1]:1:1", "{{ facts.wireguard_ip }}:389:389/tcp", "{{ address }}:1:1"]
    assert [lint.publish_port(v) for v in ok] == [None] * len(ok)
    for value in ("8080:80", "80", "0.0.0.0:80:80", "[::]:80:80", "203.0.113.5:80:80"):
        assert lint.publish_port(value)[0] == "FEHLER", value
    assert lint.publish_port("192.168.1.5:80:80")[0] == "WARNUNG"


def test_image_tags():
    for value in ("nginx", "docker.io/library/nginx:latest", "host:5000/img", "x/y:stable"):
        assert lint.image(value)[0] == "FEHLER", value
    for value in ("x/y:1", "x/y:1.28-alpine", "x/y:v2.4", "x/y@sha256:abc", "x/y:{{ v }}", "host:5000/y:3.1"):
        assert lint.image(value) is None, value
    assert lint.image("x/y:1.2.3")[0] == "WARNUNG"


def test_required_settings_and_oneshot():
    text = GOOD.replace("HealthOnFailure=kill\n", "").replace("MemoryMax=64M\n", "")
    messages = [m for _l, m in run(text)]
    assert any("HealthOnFailure=kill" in m for m in messages) and any("MemoryMax" in m for m in messages)
    assert any("Notify=healthy" in m for _l, m in run(GOOD.replace("Notify=healthy", "Notify=true")))
    # Einmal-Container (Provisionierung) wie bei havora apply ausgenommen
    assert run("[Container]\nImage=x/y:1\nContainerName=havora-identity-samba\n\n[Service]\nType=oneshot\n") == []
    # Netzwerk-Units haben keine Pflichtfelder
    assert run("[Network]\nNetworkName=havora-chat\nInternal=true\n", "havora-chat.network") == []


def test_jinja_statements_ignored():
    text = "{% for a in ['127.0.0.1'] %}\n" + GOOD + "{% endfor %}\n"
    assert run(text) == []
    assert "{%" not in lint.plain(text) and "{{" not in lint.plain("Description={{ x }}\n")


def test_naming_scheme():
    old = GOOD.replace("ContainerName=havora-identity-samba", "ContainerName=samba-dc")
    messages = [m for _l, m in run(old, "samba-dc.container")]
    assert any("ohne Präfix havora-" in m for m in messages)
    assert run(old, "samba-dc.container") == [("FEHLER", messages[0])]  # Name passt zur Datei, nur das Präfix fehlt
    messages = [m for _l, m in run(old)]
    assert messages == ["ContainerName=samba-dc weicht vom Dateinamen ab; erwartet ContainerName=havora-identity-samba"]
    missing = GOOD.replace("ContainerName=havora-identity-samba\n", "")
    assert [m for _l, m in run(missing)] == [
        "[Container] ContainerName= fehlt (Podman nennt das Objekt sonst systemd-havora-identity-samba); "
        "erwartet ContainerName=havora-identity-samba"]
    # Netz ohne NetworkName hieße systemd-havora-chat
    assert run("[Network]\nInternal=true\n", "havora-chat.network")[0][0] == "FEHLER"
    # Name aus Jinja: rendert havora apply
    assert run(GOOD.replace("ContainerName=havora-identity-samba", "ContainerName={{ name }}")) == []


def test_own_images():
    assert lint.own_image("registry.havora-it.de/havora-identity/samba:4.24", "havora-identity-samba") is None
    assert lint.own_image("docker.io/library/nginx:1.28", "havora-probe-web") is None
    assert lint.own_image("registry.havora-it.de/havora-samba:4.24", "havora-identity-samba")[0] == "WARNUNG"
    assert "passt nicht" in lint.own_image("registry.havora-it.de/havora-mail/stalwart:0.13", "havora-identity-samba")[1]


def test_multiline_jinja_comment():
    text = "{#- Kommentar\n    über mehrere Zeilen -#}\n{% set a = [1,\n  2] -%}\n[Pod]\nPodName=x\n"
    assert "Kommentar" not in lint.plain(text)
    assert "set a" not in lint.plain(text)
    assert lint.parse(text) == [(6, "Pod", "PodName", "x")]


def test_trailing_quote_in_health_cmd():
    # havora-books 0.1.0: Quadlet (Podman 5.4.2) machte daraus bun -e "fetch(…) ohne Ende
    broken = 'HealthCmd=bun -e "fetch(\'http://127.0.0.1:3000/\').then(r => process.exit(r.ok ? 0 : 1))"'
    found = run(GOOD.replace("HealthCmd=true", broken))
    assert len(found) == 1 and found[0][0] == "FEHLER" and "Unterminated" in found[0][1]
    assert run(GOOD.replace("HealthCmd=true", 'HealthStartupCmd=curl -f "http://x/"\nHealthCmd=true'))[0][0] == "FEHLER"
    # Fix aus 0.1.1: außen ', innen "
    fixed = 'HealthCmd=bun -e \'fetch("http://127.0.0.1:3000/").then(r=>process.exit(r.ok?0:1))\''
    assert run(GOOD.replace("HealthCmd=true", fixed)) == []
    for value in ('sh -c "test -f /x" && true', '"sh -c true"', "curl -f http://x/"):
        assert lint.trailing_quote("HealthCmd", value) is None, value
    for value in ('echo "a" "b"', '"a" "b"', 'echo x"'):
        assert lint.trailing_quote("HealthCmd", value)[0] == "FEHLER", value
    # wortgetrennte Schlüssel behandelt Quadlet richtig
    assert run(GOOD.replace("HealthCmd=true", 'HealthCmd=true\nExec=sh -c "echo hi"\nLabel=a="b c"')) == []

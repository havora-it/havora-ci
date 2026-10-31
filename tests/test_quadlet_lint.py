import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("lint", Path(__file__).parent.parent / "lint" / "quadlet-lint.py")
lint = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lint)

GOOD = """[Container]
Image=registry.havora-it.de/havora-samba:4.24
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


def run(text, name="x.container"):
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
    assert run("[Container]\nImage=x/y:1\n\n[Service]\nType=oneshot\n") == []
    # Netzwerk-Units haben keine Pflichtfelder
    assert run("[Network]\nInternal=true\n", "chat.network") == []


def test_jinja_statements_ignored():
    text = "{% for a in ['127.0.0.1'] %}\n" + GOOD + "{% endfor %}\n"
    assert run(text) == []
    assert "{%" not in lint.plain(text) and "{{" not in lint.plain("Description={{ x }}\n")


def test_multiline_jinja_comment():
    text = "{#- Kommentar\n    über mehrere Zeilen -#}\n{% set a = [1,\n  2] -%}\n[Pod]\nPodName=x\n"
    assert "Kommentar" not in lint.plain(text)
    assert "set a" not in lint.plain(text)
    assert lint.parse(text) == [(6, "Pod", "PodName", "x")]

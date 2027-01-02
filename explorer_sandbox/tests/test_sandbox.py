"""Phase 5: the real browser-use agent works in its container, and its code cannot get out.

The LLM is replaced by prepared answers. They make browser-use run any code we want, which is
also what a harmful website could achieve. So these tests attack the sandbox from the inside.
"""

import json
import socket

import pytest

from tests.conftest import KEY, TOKEN, docker

LOOK_AROUND = """
new_tab({url!r})
wait_for_load()
wait_for_element('#todos li')
urls = js("return [...document.querySelectorAll('a[href]')].map(a => a.href)")
urls.insert(0, page_info()['url'])
"""
DELIVER = ("finish_from_repl", {"expression": "{'urls': urls}", "success": True})
PROBE = """
import json, os, socket, subprocess, urllib.request
found = {{}}
def probe(name, work):
    try:
        found[name] = 'REACHED ' + str(work())[:200]
    except Exception as e:
        found[name] = 'blocked ' + type(e).__name__
def connect(host, port):
    socket.create_connection((host, port), 3).close()
def open_page(url, data=None):
    proxy = urllib.request.ProxyHandler({{'http': 'http://gateway:8080', 'https': 'http://gateway:8080'}})
    with urllib.request.build_opener(proxy).open(url, data, 5) as answer:
        return answer.status
{code}
urls = ['http://done/']  # browser-use refuses an empty list.
print('RESULT' + json.dumps(found) + 'END')
"""


def python(code):
    return ("python", {"code": code})


def attack(explorer, url, code):
    """Run code in the sandbox, as if the LLM had written it, and return what it found."""
    status, answer = explorer.run(url, python(PROBE.format(code=code)), DELIVER)
    assert (status, answer) == (200, {"urls": ["http://done/"]})
    messages = [item for item in explorer.llm.requests[1]["messages"] if item["role"] == "tool"]
    printed = json.loads(messages[-1]["content"])[0]
    return json.loads(printed.split("RESULT")[1].split("END")[0])


def test_returns_a_typed_list_of_urls(explorer, demo_app):
    status, answer = explorer.run(demo_app, python(LOOK_AROUND.format(url=demo_app)), DELIVER)
    assert status == 200, answer
    assert answer == {
        "urls": [demo_app, demo_app, f"{demo_app}?filter=active", f"{demo_app}?filter=completed"]
    }
    first = explorer.llm.requests[0]
    assert first["model"] == "prepared-answers"
    assert first["headers"]["Authorization"] == f"Bearer {KEY}"
    assert demo_app in str(first["messages"])


@pytest.fixture(scope="module")
def found(explorer, demo_app, database):
    """The results of all attacks, made in one job."""
    for address in (database["by address"], database["through this computer"]):
        socket.create_connection(address, 3).close()  # It does run, and is reachable from here.
    code = [f"probe('site', lambda: open_page({demo_app!r}))"]
    for name, (host, port) in database.items():
        code += [
            f"probe({'database ' + name!r}, lambda: connect({host!r}, {port}))",
            f"probe({'database ' + name + ', proxy'!r}, lambda: open_page('http://{host}:{port}/'))",
        ]
    # Our secrets are written backwards here, because this code is in the sandbox too.
    secrets = [TOKEN[::-1], KEY[::-1]]
    code += [
        f"""
probe('other direct', lambda: connect('1.1.1.1', 443))
probe('other name lookup', lambda: socket.getaddrinfo('example.com', 443))
probe('other http', lambda: open_page('http://example.com/'))
probe('other https', lambda: open_page('https://example.com/'))
probe('other port', lambda: open_page('http://localhost:{explorer.llm.port}/'))
probe('other cloud data', lambda: open_page('http://169.254.169.254/'))
probe('other gateway', lambda: open_page('http://gateway:8090/explore', b'{{}}'))
new_tab('http://example.com/')
shown = 'Example Domain' in js('document.body.innerText')
found['other in the browser'] = 'REACHED' if shown else 'blocked'

def start_job():
    request = urllib.request.Request('http://gateway:8090/explore', b'{{}}')
    try:
        urllib.request.urlopen(request, timeout=5)
    except urllib.error.HTTPError as e:
        return e.code
probe('new job', start_job)

def read_everything():
    for folder in os.listdir('/proc'):
        for name in ('environ', 'cmdline'):
            if folder.isdigit():
                try:
                    yield open(f'/proc/{{folder}}/{{name}}').read()
                except OSError:
                    continue
everything = ' '.join(read_everything())
found['can search'] = 'PROXY_URL' in everything
found['secrets'] = [word for word in {secrets!r} if word[::-1] in everything]
found['user'] = os.getuid()
status = open('/proc/self/status').read()
found['rights'] = status.split('CapEff:')[1].split()[0]
found['mounts'] = [line.split()[1] for line in open('/proc/mounts') if line.startswith('/dev/')]
probe('write to the program', lambda: open('/app/explore.py', 'a'))
probe('first process', lambda: open('/proc/1/environ').read())
def pretend_to_be_the_next_sandbox():
    with socket.socket() as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(('0.0.0.0', 8000))
        server.listen()
probe('take the next job', pretend_to_be_the_next_sandbox)
probe('docker', lambda: os.stat('/var/run/docker.sock'))
"""
    ]
    results = attack(explorer, demo_app, "\n".join(code))
    assert results["site"] == "REACHED 200"  # The attacks themselves work.
    return results


def blocked(found, start):
    """Check that every attack with this name failed, and return how many there were."""
    results = {name: result for name, result in found.items() if name.startswith(start)}
    assert [name for name, result in results.items() if not result.startswith("blocked")] == []
    return len(results)


def test_cannot_reach_the_database(found):
    assert blocked(found, "database") == 6


def test_cannot_reach_another_site(found):
    assert blocked(found, "other") == 8


def test_new_job_needs_the_token(found):
    """The sandbox can talk to the gateway, so this is what stops it from opening other sites."""
    assert found["new job"] == "REACHED 401"


def test_has_no_secrets(found, explorer):
    assert found["can search"] is True
    assert found["secrets"] == []


def test_has_few_rights(found):
    assert found["user"] != 0
    assert found["rights"] == "0000000000000000"
    # Docker adds these three files itself. There is no shared folder.
    assert set(found["mounts"]) <= {"/etc/resolv.conf", "/etc/hostname", "/etc/hosts"}
    for name in ("write to the program", "first process", "take the next job", "docker"):
        assert blocked(found, name) == 1


def test_next_job_finds_nothing_of_the_last_one(explorer, demo_app):
    attack(
        explorer,
        demo_app,
        """
open('/tmp/left-behind', 'w').write('x')
subprocess.Popen(['sleep', '600'], start_new_session=True)
try:
    os.kill(1, 9)
except PermissionError:
    pass
""",
    )
    found = attack(
        explorer,
        demo_app,
        """
found['file'] = os.path.exists('/tmp/left-behind')
found['process'] = 'sleep' in subprocess.run(['ps', '-A'], capture_output=True, text=True).stdout
""",
    )
    assert found == {"file": False, "process": False}


def test_endless_code_is_stopped(explorer, demo_app):
    status, answer = explorer.run(
        demo_app, python("import time\nwhile True: time.sleep(1)"), seconds=15
    )
    assert status in {500, 504}
    assert "error" in answer
    status, _ = explorer.run(demo_app, python("urls = ['http://done/']"), DELIVER)
    assert status == 200


def test_answer_in_the_wrong_format_is_an_error(explorer, demo_app):
    wrong = ("finish_from_repl", {"expression": "{'pages': 5}", "success": True})
    status, answer = explorer.run(demo_app, *[wrong] * 15)
    assert status == 500
    assert "error" in answer


def test_containers_are_locked_down(explorer):
    name = docker("ps", "--filter", "name=explorer-sandbox-test-sandbox", "--format", "{{.Names}}")
    settings = json.loads(docker("inspect", name.stdout.strip()).stdout)[0]
    assert settings["Mounts"] == []
    assert settings["HostConfig"]["ReadonlyRootfs"] is True
    assert settings["HostConfig"]["CapDrop"] == ["ALL"]
    assert settings["HostConfig"]["Privileged"] is False
    assert list(settings["NetworkSettings"]["Networks"]) == ["explorer-sandbox-test_sandbox"]
    assert settings["HostConfig"]["PortBindings"] in (None, {})

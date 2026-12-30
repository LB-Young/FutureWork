"""Optional Chromium regression for cached upgrades and live speaker changes."""

import os
import shutil
import threading
import time
from types import SimpleNamespace

import pytest
import uvicorn

from futurework.api.app import create_app
from futurework.config import WEB_DIRECTORY
from tests.support import sample_home


def test_reload_cached_group_ui(tmp_path, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    web = shutil.copytree(WEB_DIRECTORY, tmp_path / "web")
    monkeypatch.setattr("futurework.api.app.WEB_DIRECTORY", web)
    index = (web / "index.html").read_text()
    legacy = index
    for name in ("app.js", "responsive.css"):
        legacy = legacy.replace(f'"{name}"', f'"{name}?v=manual-compaction-1"')
        (web / name).write_text("/* cached legacy asset */")
        os.utime(web / name, (time.time() - 86400,) * 2)
    (web / "index.html").write_text(legacy)
    app = create_app(sample_home(tmp_path / "home"))
    app.state.config["server"]["event_poll_seconds"] = 0.1
    runtime = app.state.task_runtime
    speaker = SimpleNamespace(name="图像工程师")
    monkeypatch.setattr(runtime.team, "active_speakers", lambda: {"launch": [speaker.name]})
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as pw, runtime.agent.track_activity("launch"):
            browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_EXECUTABLE"))
            page = browser.new_page(reduced_motion="no-preference")
            page.set_default_timeout(5000)
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            port = server.servers[0].sockets[0].getsockname()[1]
            page.goto(f"http://127.0.0.1:{port}/")
            assert page.evaluate("typeof updateGroupSpeaker") == "undefined"
            for name in ("app.js", "responsive.css", "index.html"):
                shutil.copy(WEB_DIRECTORY / name, web / name)
            page.reload()
            page.click("#railGroups")
            page.click('[data-contact="launch"]')
            badge = page.locator(".group-speaker")
            playwright.expect(badge).to_have_text("图像工程师")
            wave = "el => getComputedStyle(el, '::before').animationName"
            assert badge.evaluate(wave) == "speaker-wave"
            speaker.name = "视频工程师"
            page.wait_for_function("""() => {
                const el = document.querySelector('.group-speaker');
                return el.textContent === '视频工程师' && el.getAnimations().length > 0;
            }""")
            page.emulate_media(reduced_motion="reduce")
            assert badge.evaluate(wave) == "none"
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)

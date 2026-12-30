"""Exercise browser revalidation across in-place frontend upgrades."""

import os
import re
import shutil

from fastapi.testclient import TestClient

from futurework.api.app import create_app
from futurework.config import WEB_DIRECTORY
from tests.support import sample_home


def test_index_revalidates_and_tracks_asset_contents(tmp_path, monkeypatch):
    web = shutil.copytree(WEB_DIRECTORY, tmp_path / "web")
    monkeypatch.setattr("futurework.api.app.WEB_DIRECTORY", web)
    client = TestClient(create_app(sample_home(tmp_path / "home")))

    def versions(path):
        page = client.get(path, headers={"If-Modified-Since": "Wed, 30 Dec 2037 12:00:00 GMT"})
        assert page.status_code == 200
        assert page.headers["cache-control"] == "no-cache"
        return dict(re.findall(r'(?:src|href)="([^"]+\.(?:css|js))\?v=([0-9a-f]+)"', page.text))

    original = versions("/")
    assert original == versions("/index.html")
    assert set(original) == {"app.js", "responsive.css", "styles.css", "message_render.js", "vendor/marked.min.js"}
    for name in ("app.js", "responsive.css"):
        asset = web / name
        stat = asset.stat()
        # Even identical file size and mtime must not reuse the old URL.
        asset.write_bytes(asset.read_bytes().replace(b"group-speaker", b"other-speaker"))
        os.utime(asset, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        current = versions("/")
        assert current[name] != original[name]
        assert current["styles.css"] == original["styles.css"]
        assert client.get(f"/{name}?v={current[name]}").content == asset.read_bytes()

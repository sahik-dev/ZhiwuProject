"""首頁的網址預覽（og:image）。"""
import io
import re

from PIL import Image

from app import config


def test_home_has_preview_image(client, monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_URL", "https://example.test")
    for path in ("/", "/leaderboard"):
        html = client.get(path).text
        assert "__PUBLIC_URL__" not in html
        url = re.search(r'property="og:image" content="([^"]+)"', html)[1]
        assert url.startswith("https://example.test/assets/og.jpg?v=")
        r = client.get(url.removeprefix("https://example.test"))
        assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
        assert Image.open(io.BytesIO(r.content)).size == (1200, 630)

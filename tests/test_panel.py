"""How the panel is served, and that it is written against the API as it is."""

import importlib.util
from pathlib import Path

import httpx2
import pytest

from counterclerk.api import Settings, create_app
from counterclerk.model import Claude

ROOT = Path(__file__).parents[1]


def visiting(panel: Path) -> httpx2.AsyncClient:
    settings = Settings(
        database_url="postgresql://nowhere",
        session_secret="x" * 32,
        tools_url="http://nowhere",
        tools_secret="x" * 32,
        model_id="claude-haiku-5-5",
        day_usd=0,
        month_usd=0,
    )
    app = create_app(settings, model=Claude("unused"), panel=panel)
    transport = httpx2.ASGITransport(app=app)
    return httpx2.AsyncClient(transport=transport, base_url="https://shop.example")


@pytest.fixture
def built(tmp_path: Path) -> Path:
    (tmp_path / "dist" / "assets").mkdir(parents=True)
    (tmp_path / "dist" / "index.html").write_text("<title>Pennywhistle Sewing</title>")
    (tmp_path / "dist" / "assets" / "index-abc123.js").write_text("1")
    (tmp_path / "secret.txt").write_text("not yours")
    return tmp_path / "dist"


@pytest.mark.anyio
async def test_the_page_is_checked_every_time_and_its_assets_are_kept(built: Path) -> None:
    async with visiting(built) as http:
        page = await http.get("/")
        script = await http.get("/assets/index-abc123.js")
        again = await http.get("/", headers={"if-none-match": page.headers["etag"]})
    assert "Pennywhistle Sewing" in page.text
    assert page.headers["cache-control"] == "no-cache"
    assert "immutable" in script.headers["cache-control"]
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert again.status_code == 304


@pytest.mark.anyio
async def test_the_panel_hides_no_route_and_opens_no_other_file(built: Path) -> None:
    async with visiting(built) as http:
        assert (await http.get("/api/shop")).status_code == 401
        assert (await http.get("/api/nothing")).status_code == 404
        for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/assets/..%2f..%2fsecret.txt"):
            answer = await http.get(path)
            assert answer.status_code == 404 and "not yours" not in answer.text


@pytest.mark.anyio
async def test_without_a_build_the_page_says_so(tmp_path: Path) -> None:
    async with visiting(tmp_path) as http:
        page = await http.get("/")
        assert page.status_code == 503 and "npm run build" in page.text
        assert (await http.get("/api/shop")).status_code == 401


def test_the_types_of_the_panel_are_the_ones_the_api_has_today() -> None:
    spec = importlib.util.spec_from_file_location("web_types", ROOT / "scripts" / "web_types.py")
    assert spec and spec.loader
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    written = (ROOT / "web" / "src" / "types.ts").read_text()
    assert written == script.from_the_api(), "run scripts/web_types.py"

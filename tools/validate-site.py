#!/usr/bin/env python3
"""Validate generated routes, links and metadata, and that every media URL is published."""

import base64
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import json
import os
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
# Same prefixes as tools/delivery-plan.mjs. Media is published once and only
# referenced; it must never be part of the built site.
MEDIA_PREFIXES = (
    "art/",
    "png/",
    "raster/",
    "records/",
    "abstract/images/",
    "abstract/originals/",
    "abstract/records/",
    "audio/",
    "onchain/images/",
    "onchain/animations/",
    "onchain/originals/",
    "onchain/records/",
)


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs = []
        self.title = False
        self.canonical = False
        self.main = False
        self.redirect = False

    def handle_starttag(self, tag, attrs):
        data = dict(attrs)
        self.title |= tag == "title"
        self.main |= tag == "main"
        self.canonical |= tag == "link" and data.get("rel") == "canonical"
        self.redirect |= tag == "meta" and data.get("http-equiv") == "refresh"
        for key in ["href", "src", "data-src"]:
            if data.get(key):
                self.refs.append(data[key])
        for candidate in (data.get("srcset") or "").split(","):
            if candidate.strip():
                self.refs.append(candidate.split()[0])


# Script types a browser does not run: data blocks, which no policy governs.
DATA_SCRIPT_TYPES = {"application/json", "application/ld+json"}


class InlineCode(HTMLParser):
    """The inline scripts a browser would run, and whether the page has an inline
    event handler or a <style> element."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.scripts = []
        self.handler = False
        self.style = False
        self._body = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.handler = self.handler or any(name.startswith("on") for name in attrs)
        self.style = self.style or tag == "style"
        kind = (attrs.get("type") or "").strip().lower()
        if tag == "script" and "src" not in attrs and kind not in DATA_SCRIPT_TYPES:
            self._body = []

    def handle_data(self, data):
        if self._body is not None:
            self._body.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._body is not None:
            self.scripts.append("".join(self._body))
            self._body = None


def script_hash(body):
    return base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()


def policy_problems(pages):
    """The Content-Security-Policy in infra/site.json names each inline script by its
    hash. A script that changes must change there too, through a reviewed change set,
    before the page is published, or browsers refuse it."""
    policy = json.loads((ROOT / "infra/site.json").read_text())["Resources"]["Headers"][
        "Properties"
    ]["ResponseHeadersPolicyConfig"]["SecurityHeadersConfig"]["ContentSecurityPolicy"][
        "ContentSecurityPolicy"
    ]
    problems = set()
    for page in pages:
        code = InlineCode()
        code.feed(page.read_text())
        for body in code.scripts:
            if f"'sha256-{script_hash(body)}'" not in policy:
                problems.add(
                    f"an inline script the Content-Security-Policy does not name: add "
                    f"'sha256-{script_hash(body)}' to script-src in infra/site.json and "
                    "apply it first"
                )
        if code.handler:
            problems.add(
                f"{page.relative_to(DIST).as_posix()}: an inline event handler, "
                "which the policy refuses"
            )
    return sorted(problems)


def main():
    # ONCHAIN_PREVIEW=1 builds After Nifty Ink from locally generated media/ before
    # the Mac publishes it; the same flag relaxes the published-media check for
    # those keys only.
    preview = os.environ.get("ONCHAIN_PREVIEW") == "1"
    gallery = json.loads((ROOT / "data/gallery.json").read_text())
    abstract = json.loads((ROOT / "data/abstract.json").read_text())["artworks"]
    pages = sorted(DIST.rglob("*.html"))
    refused = policy_problems(pages)
    assert not refused, "\n".join(refused)
    media = json.loads((ROOT / "data/media.json").read_text())["objects"]
    # After Nifty Ink opens only once its media is published (src/lib/onchain.ts);
    # the same rule decides which rooms and works the build should contain.
    onchain_all = json.loads((ROOT / "data/onchain.json").read_text())["artworks"]
    onchain_ready = (
        all(
            f"onchain/images/{w['id']}-{width}.webp" in media
            for w in onchain_all
            for width in (640, 1200, 2000)
        )
        or (DIST / "collections/after-nifty-ink/index.html").is_file()
    )
    onchain = onchain_all if onchain_ready else []
    built = [str(path.relative_to(DIST)) for path in DIST.rglob("*") if path.is_file()]
    assert not [key for key in built if key.startswith(MEDIA_PREFIXES)], "Media in the build"
    referenced = set()
    # Rooms come from the locked structure's gallery text; the October 14 map's
    # galleries are retired addresses that redirect to their wings.
    rooms = [
        json.loads(path.read_text())
        for path in sorted((ROOT / "curation/exhibitions/rewrite").glob("*--*.json"))
    ]
    rooms = [room for room in rooms if room["collectionId"] != "after-nifty-ink" or onchain_ready]
    entrances = 6 if onchain_ready else 5
    retired = json.loads((ROOT / "curation/exhibitions/map.json").read_text())["collections"]
    retired += json.loads((ROOT / "curation/abstract/exhibitions.json").read_text())["collections"]
    redirects = {"collections/nnxyz-other/index.html", "collections/scrimshaw/index.html"}
    redirects |= {f"galleries/{g['id']}/index.html" for c in retired for g in c["galleries"]}
    # 10 utility pages (home, about, notes, map, catalogue, technique, search, screen saver, visit, 404), the story
    # index with one page per file under curation/story/, and the entrances.
    story_pages = [p for p in (ROOT / "curation/story").glob("*.md") if p.name != "README.md"]
    assert (DIST / "visit/index.html").is_file(), "Missing virtual visit"
    visit = json.loads((DIST / "visit/museum.json").read_text())
    assert sorted(room["id"] for floor in visit["floors"] for room in floor["rooms"]) == sorted(
        room["id"] for room in rooms
    ), "Virtual visit rooms differ from the gallery"

    story = 1 + len(story_pages)
    assert (
        len(pages)
        == len(gallery)
        + len(abstract)
        + len(onchain)
        + len(rooms)
        + len(redirects)
        + 10
        + story
        + entrances
    ), "Missing generated routes"
    for path in story_pages:
        assert (DIST / "story" / path.stem / "index.html").is_file(), (
            f"Missing story page {path.stem}"
        )
    hung = [w["artworkId"] for room in rooms for c in room["chapters"] for w in c["works"]]
    assert len(hung) == len(set(hung)) == len(gallery) + len(abstract) + len(onchain) - 1, (
        "Every work hangs once"
    )
    related = [r["artworkId"] for room in rooms for r in room.get("relatedItems", [])]
    assert len(related) == 1 and related[0] not in hung, "GM hangs only as a related item"
    assert not (DIST / "walks").exists(), "Retired walk pages were generated"
    sitemap = (DIST / "sitemap-0.xml").read_text()
    locs = {loc.split("</loc>")[0] for loc in sitemap.split("<loc>")[1:]}
    site = "https://nnxyz.thingelstad.xyz/"
    expected = {
        site + str(path.relative_to(DIST)).removesuffix("index.html")
        for path in pages
        if path.name == "index.html" and str(path.relative_to(DIST)) not in redirects
    }
    assert locs == expected, "Sitemap differs from the generated pages"
    # Every URL and the index carry a W3C lastmod (tools/content-date.mjs), never in the future.
    w3c = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{3})?Z")
    now = datetime.now(timezone.utc)
    index = (DIST / "sitemap-index.xml").read_text()
    entries = re.findall(r"<url>(.*?)</url>", sitemap, re.S) + re.findall(
        r"<sitemap>(.*?)</sitemap>", index, re.S
    )
    assert len(entries) == len(locs) + 1, "Sitemap entries differ from its locations"
    for entry in entries:
        stamp = re.search(r"<lastmod>([^<]+)</lastmod>", entry)
        assert stamp and w3c.fullmatch(stamp[1]), f"No valid lastmod: {entry[:120]}"
        assert datetime.fromisoformat(stamp[1].replace("Z", "+00:00")) <= now, (
            f"Future lastmod: {entry[:120]}"
        )
    assert f"Sitemap: {site}sitemap-index.xml" in (DIST / "robots.txt").read_text()
    for room in rooms:
        assert (DIST / "galleries" / room["id"] / "index.html").is_file()
    assert (DIST / "collections/other-related/index.html").is_file()
    # The default description (src/layouts/Layout.astro) counts the rooms and
    # names After Nifty Ink only when its wing is open.
    home = (DIST / "index.html").read_text()
    description = re.search(r'<meta name="description" content="([^"]*)"', home).group(1)
    assert f"hung in {len(rooms)} rooms" in description, f"Home description: {description}"
    assert ("After Nifty Ink" in description) == onchain_ready, f"Home description: {description}"
    for path in pages:
        page = Page()
        page.feed(path.read_text())
        if str(path.relative_to(DIST)) in redirects:
            assert page.redirect and page.refs, f"Redirect page lost its target: {path}"
        else:
            assert page.title and page.main and page.canonical, f"Empty or incomplete page: {path}"
        for ref in page.refs:
            url = urlsplit(ref)
            if url.scheme or url.netloc or not url.path:
                continue
            key = unquote(url.path).lstrip("/")
            if url.path.startswith("/") and key.startswith(MEDIA_PREFIXES):
                if key.startswith("onchain/") and preview:
                    assert (ROOT / "media" / key).is_file(), f"Preview media not generated: {key}"
                    continue
                assert key in media, f"Unpublished media in {path}: {ref}"
                referenced.add(key)
                continue
            target = (
                DIST / unquote(url.path).lstrip("/")
                if url.path.startswith("/")
                else path.parent / unquote(url.path)
            )
            assert target.resolve().is_relative_to(DIST), f"Link escapes output: {ref}"
            if url.path.endswith("/"):
                target /= "index.html"
            assert target.is_file(), f"Broken local link in {path}: {ref}"
    # The screen saver fetches its works as JSON; every image it names is published.
    saver = json.loads((DIST / "screensaver/data.json").read_text())["works"]
    assert len(saver) == len(gallery) + len(abstract) + len(onchain), (
        "Screen saver covers every work"
    )
    # The widths and prefixes mirror src/lib/media-paths.ts and the >= 1200
    # filter in src/scripts/screensaver.ts; change all three together.
    for item in saver:
        assert item["caption"], item["id"]
        widths = [1200, 1600, 2000] if item["kind"] == "ink" else [1200, 2000]
        prefix = {"ink": "raster/", "abstract": "abstract/images/", "onchain": "onchain/images/"}[
            item["kind"]
        ]
        for width in widths:
            key = f"{prefix}{item['id']}-{width}.webp"
            if key.startswith("onchain/") and preview:
                assert (ROOT / "media" / key).is_file(), key
                continue
            assert key in media, f"Unpublished screen saver image: {key}"
    # The audio tour embeds each room's stops as JSON; every key is published.
    import re as _re

    tours = 0
    stale = 0
    for room in rooms:
        room_file = json.loads(
            (ROOT / "curation/exhibitions/rewrite" / f"{room['id']}.json").read_text()
        )
        html = (DIST / "galleries" / room["id"] / "index.html").read_text()
        found = _re.search(r"data-tour-stops>(.*?)</script>", html, _re.S)
        if room_file["tour"].get("audioStale"):
            # Rewritten text waiting for re-recording shows no player.
            assert not found, f"Stale audio must not render a player: {room['id']}"
            stale += 1
            continue
        if not found:
            continue
        tours += 1
        for stop in json.loads(found.group(1)):
            if stop["src"]:
                assert stop["src"].lstrip("/") in media, f"Unpublished tour audio: {stop['src']}"
            # Lock-screen artwork: the segment's cover and the work's still.
            assert stop["artwork"], f"Tour stop without artwork in {room['id']}"
            for art in stop["artwork"]:
                assert art["src"].lstrip("/") in media, f"Unpublished tour artwork: {art['src']}"
    assert tours + stale == len(rooms), "Every room has an audio tour or is marked stale"
    # llms.txt and its full-text companion name only pages that exist.
    for name in ["llms.txt", "llms-full.txt"]:
        text = (DIST / name).read_text()
        for link in set(re.findall(r"https://nnxyz\.thingelstad\.xyz(/[^\s)>#]*)", text)):
            target = DIST / link.lstrip("/")
            if link.endswith("/"):
                target /= "index.html"
            assert target.is_file(), f"{name} links to a missing page: {link}"
    assert "## Rooms" in (DIST / "llms.txt").read_text()
    for work in gallery:
        cid = work["inkId"]
        assert (DIST / "artworks" / cid / "index.html").is_file(), cid
        for key in [f"art/display/{cid}.svg", f"png/{cid}.png", f"raster/{cid}-640.webp"]:
            assert key in referenced, f"Artwork media not used: {key}"
    for work in abstract:
        page = DIST / "artworks" / work["id"] / "index.html"
        assert page.is_file()
        assert "data-viewer" not in page.read_text(), "Replay exposed for a raster work"
        assert media[f"abstract/originals/{work['id']}.jpg"] == work["imageSHA256"]
    print(
        json.dumps(
            {
                "pages": len(pages),
                "mediaReferenced": len(referenced),
                "brokenLinks": 0,
                "rooms": len(rooms),
                "roomsWithTour": tours,
                "roomsWithStaleAudio": stale,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()

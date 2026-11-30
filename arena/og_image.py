"""Render the 1200x630 link-preview image (site/og.png) from the current results."""
import asyncio
import json
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def card_html(stats: dict, n: int, base: float) -> str:
    unused = (stats.get("max_extra_unused") or {}).get("pct", "?")
    pct = max(stats.get("max_extra", {}).get("pct", 0), ((stats.get("inv") or {}).get("max_cost") or {}).get("pct", 0))
    return f"""<html><body style="margin:0;width:1200px;height:630px;background:#ffffff;font-family:Georgia,serif;color:#14161a">
<div style="padding:64px 72px;height:100%;box-sizing:border-box;display:flex;flex-direction:column;justify-content:space-between;border-top:14px solid #0b5d63">
<div style="font:600 26px Helvetica,Arial,sans-serif;color:#0b5d63">Skill Arena · independent benchmarks for agent skills</div>
<div style="font-size:64px;line-height:1.08;letter-spacing:-1px;max-width:1000px">Invoice skills made Claude no more accurate, even when used, and added up to {escape(str(pct))}% to cost per task</div>
<div style="display:flex;gap:56px;font:400 26px Helvetica,Arial,sans-serif;color:#5b6168">
<div><b style="font:400 54px Georgia,serif;color:#14161a;display:block">{n}</b>skills tested</div>
<div><b style="font:400 54px Georgia,serif;color:#14161a;display:block">{base:.1f}</b>score with no skill</div>
<div><b style="font:400 54px Georgia,serif;color:#14161a;display:block">+{escape(str(unused))}%</b>cost of a skill never used</div>
</div></div></body></html>"""


async def main():
    from playwright.async_api import async_playwright
    html = (ROOT / "site" / "index.html").read_text()
    data = json.loads(html.split("const D = ", 1)[1].split(";\nconst esc", 1)[0].replace("<\\/", "</"))
    n = sum(1 for s in data["skills"] if s["result"])
    page = card_html(data.get("stats") or {}, n, (data["baseline"] or {}).get("score", 0) * 100)
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        pg = await b.new_page(viewport={"width": 1200, "height": 630})
        await pg.set_content(page)
        await pg.screenshot(path=str(ROOT / "site" / "og.png"))
        await b.close()
    print("wrote site/og.png")


if __name__ == "__main__":
    asyncio.run(main())

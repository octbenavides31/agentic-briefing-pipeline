"""
Renders one self-contained HTML file.

No build step, no bundler, no CDN. The output opens from a file:// URL on a
machine with no network, which is the whole reason it renders to a single file
instead of a served app. The people who read these are not going to run a dev
server, and a briefing that depends on a CDN being up is a briefing that
eventually shows up blank.

Everything from a source is escaped before it lands in the document. A feed is
untrusted input, and a title containing a script tag is not a hypothetical.
"""

from html import escape

CSS = """
:root { color-scheme: light dark; --bg:#fff; --fg:#16181d; --mut:#5c6370;
        --line:#e3e6ea; --card:#fbfcfd; --accent:#1c6fd6; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#14161a; --fg:#e8eaed; --mut:#9aa2ad; --line:#282c33;
          --card:#1b1e24; --accent:#6aa9f0; }
}
* { box-sizing: border-box; }
body { margin:0; padding:2rem 1rem; background:var(--bg); color:var(--fg);
       font:15px/1.6 ui-sans-serif,system-ui,-apple-system,Segoe UI,sans-serif; }
.wrap { max-width: 860px; margin: 0 auto; }
h1 { font-size:1.5rem; margin:0 0 .25rem; }
.sub { color:var(--mut); font-size:.85rem; margin-bottom:1.5rem; }
.tiles { display:flex; flex-wrap:wrap; gap:.75rem; margin-bottom:1.5rem; }
.tile { flex:1 1 8rem; border:1px solid var(--line); border-radius:8px;
        padding:.7rem .9rem; background:var(--card); }
.tile b { display:block; font-size:1.35rem; }
.tile span { color:var(--mut); font-size:.75rem; text-transform:uppercase;
             letter-spacing:.04em; }
.brief { border:1px solid var(--line); border-left:3px solid var(--accent);
         border-radius:8px; padding:.4rem 1rem; background:var(--card);
         margin-bottom:1.75rem; }
.item { border-top:1px solid var(--line); padding:.9rem 0; }
.item a { color:var(--fg); text-decoration:none; font-weight:600; }
.item a:hover { color:var(--accent); }
.meta { color:var(--mut); font-size:.78rem; margin-top:.25rem; }
.badge { display:inline-block; border-radius:4px; padding:.05rem .4rem;
         font-size:.7rem; font-weight:700; margin-right:.4rem; }
.new { background:var(--accent); color:#fff; }
.score { border:1px solid var(--line); color:var(--mut); }
.why { color:var(--mut); font-size:.8rem; margin-top:.3rem; font-style:italic; }
.degraded { border:1px solid #d9a441; background:#d9a44118; border-radius:8px;
            padding:.6rem .9rem; margin-bottom:1.5rem; font-size:.85rem; }
footer { color:var(--mut); font-size:.75rem; margin-top:2.5rem;
         border-top:1px solid var(--line); padding-top:1rem; }
"""


def _markdown_ish(text):
    """Deliberately tiny. The briefing is written by the agent stage in a known
    subset of markdown, so a full parser here would be a dependency bought for
    nothing."""
    out, in_list = [], False
    for line in escape(text).splitlines():
        stripped = line.strip()
        if stripped.startswith("- "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{_bold(stripped[2:])}</li>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        if stripped.startswith("# "):
            out.append(f"<h2>{stripped[2:]}</h2>")
        elif stripped:
            out.append(f"<p>{_bold(stripped)}</p>")
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


def _bold(text):
    parts = text.split("**")
    return "".join(p if i % 2 == 0 else f"<strong>{p}</strong>" for i, p in enumerate(parts))


def render(store, analysis, briefing, meta, deeplinks=()):
    items = store.ranked()
    scored = sorted(
        items,
        key=lambda r: (-(analysis.get(r["url"], {}).get("score", -1)), r["url"]),
    ) if analysis else items

    tiles = [
        ("active", len(store.active)),
        ("new this run", len(store.new_items())),
        ("analyzed", len(analysis)),
        ("archived", len(store.archive)),
    ]
    tile_html = "".join(
        f'<div class="tile"><b>{value}</b><span>{escape(label)}</span></div>'
        for label, value in tiles
    )

    banner = ""
    if not analysis:
        banner = ('<div class="degraded">Analysis stage did not run. '
                  'This briefing is the raw ranked feed, which is the intended '
                  'degraded mode rather than a failure.</div>')

    rows = []
    for rec in scored[:40]:
        entry = analysis.get(rec["url"], {})
        badges = ""
        if rec.get("is_new"):
            badges += '<span class="badge new">NEW</span>'
        if "score" in entry:
            badges += f'<span class="badge score">{int(entry["score"])}</span>'
        why = f'<div class="why">{escape(entry["why"])}</div>' if entry.get("why") else ""
        seen = f' |seen {rec["times_seen"]}x' if rec.get("times_seen", 1) > 1 else ""
        rows.append(
            f'<div class="item">{badges}'
            f'<a href="{escape(rec["url"])}">{escape(rec["title"])}</a>'
            f'<div class="meta">{escape(rec["source"])} |'
            f'{escape(rec["published"][:10])}{seen}</div>{why}</div>'
        )

    links = "".join(
        f'<div class="item"><a href="{escape(url)}">{escape(name)}</a>'
        f'<div class="meta">no feed available, check manually</div></div>'
        for name, url in deeplinks
    )
    if links:
        links = "<h2>Sources with no feed</h2>" + links

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Briefing</title><style>{CSS}</style></head>
<body><div class="wrap">
<h1>Briefing</h1>
<div class="sub">generated {escape(meta['generated'])} |
{meta['sources_ok']}/{meta['sources_total']} sources returned data</div>
<div class="tiles">{tile_html}</div>
{banner}
<div class="brief">{_markdown_ish(briefing) if briefing else '<p>No briefing text.</p>'}</div>
{''.join(rows)}
{links}
<footer>Self-contained. No network requests, no external assets.
All data in this demo is synthetic.</footer>
</div></body></html>
"""

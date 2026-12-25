#!/usr/bin/env python3
"""Sync staged DiscordChatExporter JSON and media into the archive Git repo
and render Obsidian-friendly Markdown transcripts plus a top-level index."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import urllib.parse
from pathlib import Path
from typing import Any

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"}


def load_json_without_exported_at(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, dict):
        data = dict(data)
        data.pop("exportedAt", None)
    return data


def sync_json_files(staging_json: Path, repo_json: Path) -> list[Path]:
    staged_files = sorted(staging_json.rglob("*.json"))
    if not staged_files:
        raise RuntimeError(
            f"Refusing to sync empty export: no JSON files found under {staging_json}"
        )

    repo_json.mkdir(parents=True, exist_ok=True)
    staged_rel_paths: set[Path] = set()

    for src in staged_files:
        rel = src.relative_to(staging_json)
        staged_rel_paths.add(rel)
        dst = repo_json / rel
        dst.parent.mkdir(parents=True, exist_ok=True)

        should_copy = True
        if dst.exists():
            try:
                if load_json_without_exported_at(src) == load_json_without_exported_at(dst):
                    should_copy = False
            except (json.JSONDecodeError, OSError):
                should_copy = True

        if should_copy:
            shutil.copy2(src, dst)

    for existing in sorted(repo_json.rglob("*.json")):
        rel = existing.relative_to(repo_json)
        if rel not in staged_rel_paths:
            existing.unlink()

    prune_empty_dirs(repo_json)
    return sorted(repo_json.rglob("*.json"))


def sync_media_files(media_cache: Path, repo_media: Path, max_media_bytes: int) -> tuple[set[str], list[dict[str, Any]]]:
    repo_media.mkdir(parents=True, exist_ok=True)
    kept_names: set[str] = set()
    skipped: list[dict[str, Any]] = []

    if media_cache.exists():
        for src in sorted(media_cache.iterdir()):
            if not src.is_file():
                continue
            size = src.stat().st_size
            if size > max_media_bytes:
                skipped.append(
                    {
                        "fileName": src.name,
                        "sizeBytes": size,
                        "reason": f"exceeds {max_media_bytes} byte Git limit",
                    }
                )
                continue
            kept_names.add(src.name)
            dst = repo_media / src.name
            if not dst.exists() or dst.stat().st_size != size:
                shutil.copy2(src, dst)

    for existing in sorted(repo_media.iterdir()):
        if existing.name == "SKIPPED_LARGE_FILES.json":
            continue
        if existing.is_file() and existing.name not in kept_names:
            existing.unlink()

    manifest = repo_media / "SKIPPED_LARGE_FILES.json"
    if skipped:
        manifest.write_text(json.dumps(skipped, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    elif manifest.exists():
        manifest.unlink()

    return kept_names, skipped


def prune_empty_dirs(root: Path) -> None:
    if not root.exists():
        return
    for dirpath in sorted((p for p in root.rglob("*") if p.is_dir()), reverse=True):
        try:
            dirpath.rmdir()
        except OSError:
            pass


def yaml_escape(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def md_table_cell(value: str) -> str:
    return " ".join(value.splitlines()).replace("|", r"\|").strip()


def format_media_link(url: str, label: str, md_path: Path, repo_media: Path, kept_media: set[str], max_media_mb: int) -> str:
    if not url:
        return label
    if url.startswith(("http://", "https://")):
        return f"[{label}]({url})"

    basename = Path(url).name
    if basename in kept_media:
        rel = os.path.relpath(repo_media / basename, md_path.parent)
        encoded = urllib.parse.quote(Path(rel).as_posix(), safe="/")
        if Path(basename).suffix.lower() in IMAGE_EXTENSIONS:
            return f"![{label}]({encoded})"
        return f"[{label}]({encoded})"
    return f"`{label}` *(media skipped: exceeded {max_media_mb} MiB Git limit)*"


def render_channel_markdown(data: dict[str, Any], md_path: Path, repo_media: Path, kept_media: set[str], max_media_mb: int) -> str:
    guild = data.get("guild") or {}
    channel = data.get("channel") or {}
    messages = data.get("messages") or []

    guild_name = str(guild.get("name") or "Unknown Server")
    category = str(channel.get("category") or "Uncategorized")
    channel_name = str(channel.get("name") or md_path.stem)
    channel_id = str(channel.get("id") or "")
    channel_type = str(channel.get("type") or "")
    topic = str(channel.get("topic") or "").strip()

    msg_by_id = {str(m.get("id")): m for m in messages if m.get("id")}

    lines: list[str] = [
        "---",
        f"guild: {yaml_escape(guild_name)}",
        f"category: {yaml_escape(category)}",
        f"channel: {yaml_escape(channel_name)}",
        f"channel_id: {yaml_escape(channel_id)}",
        f"channel_type: {yaml_escape(channel_type)}",
        f"message_count: {len(messages)}",
        "---",
        "",
        f"# {channel_name}",
        "",
    ]

    if topic:
        for topic_line in topic.splitlines():
            lines.append(f"> {topic_line}")
        lines.append("")

    if not messages:
        lines.append("*No messages in this channel.*")
        lines.append("")
        return "\n".join(lines)

    current_day: str | None = None
    for msg in messages:
        ts = str(msg.get("timestamp") or "")
        day = ts[:10] if len(ts) >= 10 else "Unknown Date"
        time_part = ts[11:19] + "Z" if len(ts) >= 19 else ts

        if day != current_day:
            current_day = day
            lines.extend([f"## {day}", ""])

        author = msg.get("author") or {}
        author_name = str(author.get("nickname") or author.get("name") or "Unknown")
        edited = " *(edited)*" if msg.get("timestampEdited") else ""
        pinned = " [pinned]" if msg.get("isPinned") else ""
        lines.append(f"### {author_name} — {time_part}{edited}{pinned}")

        ref = msg.get("reference") or {}
        ref_id = str(ref.get("messageId") or "")
        if ref_id:
            ref_msg = msg_by_id.get(ref_id)
            if ref_msg:
                ref_author = (ref_msg.get("author") or {}).get("nickname") or (ref_msg.get("author") or {}).get("name") or "Unknown"
                ref_snippet = str(ref_msg.get("content") or "").replace("\n", " ").strip()[:120]
                lines.append(f"> Replying to **{ref_author}**: {ref_snippet or '(attachment/embed)'}")
            else:
                lines.append(f"> Replying to message `{ref_id}`")

        content = str(msg.get("content") or "").strip()
        if content:
            lines.append("")
            lines.append(content)

        for att in msg.get("attachments") or []:
            att_name = str(att.get("fileName") or "attachment")
            att_url = str(att.get("url") or "")
            lines.append("")
            lines.append(format_media_link(att_url, att_name, md_path, repo_media, kept_media, max_media_mb))

        for emb in msg.get("embeds") or []:
            title = str(emb.get("title") or "").strip()
            desc = str(emb.get("description") or "").strip()
            url = str(emb.get("url") or "").strip()
            fields = emb.get("fields") or []
            if title or desc or url or fields:
                lines.append("")
                if title and url:
                    lines.append(f"> **[{title}]({url})**")
                elif title:
                    lines.append(f"> **{title}**")
                elif url:
                    lines.append(f"> {url}")
                if desc:
                    for desc_line in desc.splitlines():
                        lines.append(f"> {desc_line}")
                for field in fields:
                    fname = str(field.get("name") or "").strip()
                    fval = str(field.get("value") or "").strip()
                    if fname or fval:
                        fval_lines = fval.splitlines() or [""]
                        lines.append(f"> - **{fname}**: {fval_lines[0]}")
                        for cont_line in fval_lines[1:]:
                            lines.append(f">   {cont_line}")

        stickers = msg.get("stickers") or []
        if stickers:
            names = ", ".join(str(s.get("name") or "sticker") for s in stickers)
            lines.append("")
            lines.append(f"*Stickers: {names}*")

        reactions = msg.get("reactions") or []
        if reactions:
            parts = []
            for r in reactions:
                emoji = (r.get("emoji") or {}).get("name") or "?"
                count = r.get("count") or 0
                parts.append(f"{emoji} {count}")
            lines.append("")
            lines.append(f"*Reactions: {' · '.join(parts)}*")

        lines.append("")

    return "\n".join(lines)


def write_if_changed(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_text(encoding="utf-8") == content:
        return
    path.write_text(content, encoding="utf-8")


def render_all(repo_dir: Path, json_files: list[Path], kept_media: set[str], skipped_media: list[dict[str, Any]], max_media_mb: int) -> None:
    repo_json = repo_dir / "json"
    repo_md = repo_dir / "markdown"
    repo_media = repo_dir / "media"
    repo_md.mkdir(parents=True, exist_ok=True)

    expected_md: set[Path] = set()
    index_by_category: dict[str, list[dict[str, Any]]] = {}
    guild_name = "Discord Archive"

    for json_path in json_files:
        with json_path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        rel_json = json_path.relative_to(repo_json)
        rel_md = rel_json.with_suffix(".md")
        md_path = repo_md / rel_md
        expected_md.add(rel_md)

        md_text = render_channel_markdown(data, md_path, repo_media, kept_media, max_media_mb)
        write_if_changed(md_path, md_text)

        guild = data.get("guild") or {}
        if guild.get("name"):
            guild_name = str(guild["name"])
        channel = data.get("channel") or {}
        category = str(channel.get("category") or "Uncategorized")
        index_by_category.setdefault(category, []).append(
            {
                "name": str(channel.get("name") or rel_md.stem),
                "type": str(channel.get("type") or ""),
                "messages": len(data.get("messages") or []),
                "md_rel": Path("markdown", rel_md).as_posix(),
                "json_rel": Path("json", rel_json).as_posix(),
            }
        )

    for existing_md in sorted(repo_md.rglob("*.md")):
        if existing_md.relative_to(repo_md) not in expected_md:
            existing_md.unlink()
    prune_empty_dirs(repo_md)

    readme_lines = [
        f"# {guild_name} — Discord Archive",
        "",
        "Automated daily export containing structured JSON (`json/`), Obsidian-friendly Markdown (`markdown/`), and media attachments (`media/`).",
        "",
    ]
    if skipped_media:
        readme_lines.extend(
            [
                f"> Note: {len(skipped_media)} media file(s) exceeded the {max_media_mb} MiB Git size limit and are listed in `media/SKIPPED_LARGE_FILES.json`.",
                "",
            ]
        )

    for category in sorted(index_by_category):
        readme_lines.extend([f"## {category}", ""])
        readme_lines.append("| Channel / Thread | Type | Messages | Markdown | JSON |")
        readme_lines.append("|---|---|---:|---|---|")
        for entry in sorted(index_by_category[category], key=lambda e: e["name"].lower()):
            md_link = urllib.parse.quote(entry["md_rel"], safe="/")
            json_link = urllib.parse.quote(entry["json_rel"], safe="/")
            name_cell = md_table_cell(entry["name"])
            type_cell = md_table_cell(entry["type"])
            readme_lines.append(
                f"| {name_cell} | {type_cell} | {entry['messages']} | [Markdown]({md_link}) | [JSON]({json_link}) |"
            )
        readme_lines.append("")

    write_if_changed(repo_dir / "README.md", "\n".join(readme_lines))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--staging-json", type=Path, required=True)
    parser.add_argument("--media-cache", type=Path, required=True)
    parser.add_argument("--repo-dir", type=Path, required=True)
    parser.add_argument("--max-media-mb", type=int, default=25)
    args = parser.parse_args()

    max_media_bytes = args.max_media_mb * 1024 * 1024
    try:
        json_files = sync_json_files(args.staging_json, args.repo_dir / "json")
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
    kept_media, skipped_media = sync_media_files(args.media_cache, args.repo_dir / "media", max_media_bytes)
    render_all(args.repo_dir, json_files, kept_media, skipped_media, args.max_media_mb)


if __name__ == "__main__":
    main()

"""Automated audit suite for Project Wiki documentation, media assets, and diagram syntax."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from PIL import Image

from kvmd_mcp.scopes import ALL_SCOPES
from kvmd_mcp.tools import TOOL_REGISTRY

REPO_ROOT = Path(__file__).resolve().parent.parent
WIKI_DIR = REPO_ROOT / "docs" / "wiki"
IMAGES_DIR = WIKI_DIR / "images"

WIKI_PAGES = [
    "Home.md",
    "Sidebar.md",
    "_Sidebar.md",
    "Architecture-and-Security.md",
    "Installation-and-Packaging.md",
    "Authentication-OAuth-and-Bearer.md",
    "Capability-Scopes-and-MCP-Tools.md",
    "Agent-Quickstart-and-llms-txt.md",
    "Troubleshooting-and-Audit-Logs.md",
]

EXPECTED_IMAGES = [
    "wiki-admin-overview.png",
    "wiki-scope-matrix.png",
    "wiki-oauth-code.png",
    "wiki-approve-page.png",
    "wiki-bearer-modal.png",
    "wiki-live-clients-and-audit.png",
]

BANNED_BUZZWORDS = [
    "luxury",
    "premium",
    "blazingly fast",
    "state-of-the-art",
    "revolutionize",
    "seamless",
]


def test_positive_wiki_files_and_images_exist() -> None:
    """Verify all 8 mandatory wiki markdown files and 6 hero screenshots exist on disk."""
    assert WIKI_DIR.is_dir(), f"Wiki directory not found: {WIKI_DIR}"
    assert IMAGES_DIR.is_dir(), f"Images directory not found: {IMAGES_DIR}"

    for page_name in WIKI_PAGES:
        page_path = WIKI_DIR / page_name
        assert page_path.is_file(), f"Missing wiki page: {page_name}"
        assert page_path.stat().st_size > 100, f"Wiki page too small or empty: {page_name}"

    for img_name in EXPECTED_IMAGES:
        img_path = IMAGES_DIR / img_name
        assert img_path.is_file(), f"Missing wiki image: {img_name}"
        assert img_path.stat().st_size > 1024, f"Image file too small or empty: {img_name}"


def test_positive_wiki_images_valid_png_and_dimensions() -> None:
    """Verify all embedded wiki images are valid PNGs with distinct SHA-256 hashes."""
    seen_hashes: dict[str, str] = {}
    for img_name in EXPECTED_IMAGES:
        img_path = IMAGES_DIR / img_name
        data = img_path.read_bytes()
        img_hash = hashlib.sha256(data).hexdigest()
        assert img_hash not in seen_hashes, (
            f"Duplicate screenshot detected: {img_name} has same SHA-256 as {seen_hashes[img_hash]}"
        )
        seen_hashes[img_hash] = img_name

        with Image.open(img_path) as img:
            assert img.format == "PNG", f"Image {img_name} format is {img.format}, expected PNG"
            width, height = img.size
            assert width >= 320, f"Image {img_name} width {width} is too small"
            assert height >= 200, f"Image {img_name} height {height} is too small"


def test_positive_wiki_links_and_images_resolve() -> None:
    """Verify every relative markdown link and image embed in wiki pages resolves on disk."""
    link_pattern = re.compile(r"!?\[([^\]]*)\]\(([^)]+)\)")

    for md_file in WIKI_DIR.glob("*.md"):
        content = md_file.read_text(encoding="utf-8")
        matches = link_pattern.findall(content)
        for alt_text, target in matches:
            # Strip anchors if present
            target_clean = target.split("#")[0].strip()
            if not target_clean:
                # Internal anchor link (#heading)
                continue
            if target_clean.startswith("http://") or target_clean.startswith("https://"):
                # External URL
                continue
            if target_clean.startswith("mailto:"):
                continue

            target_path = (md_file.parent / target_clean).resolve()
            assert target_path.exists(), (
                f"Broken link in {md_file.name}: [{alt_text}]({target}) "
                f"resolves to non-existent path: {target_path}"
            )


def test_positive_100_percent_scope_and_tool_coverage_parity() -> None:
    """Verify 100% scope and tool parity in Capability-Scopes-and-MCP-Tools.md."""
    tools_doc_path = WIKI_DIR / "Capability-Scopes-and-MCP-Tools.md"
    assert tools_doc_path.is_file()
    doc_content = tools_doc_path.read_text(encoding="utf-8")

    # 1. Assert all 12 scopes documented
    for scope_slug in ALL_SCOPES:
        assert f"`{scope_slug}`" in doc_content, (
            f"Scope '{scope_slug}' not documented in {tools_doc_path.name}"
        )

    # 2. Assert all 33 tools documented
    for tool_name, tool_spec in TOOL_REGISTRY.items():
        assert f"`{tool_name}`" in doc_content, (
            f"Tool '{tool_name}' not documented in {tools_doc_path.name}"
        )
        assert tool_spec.required_scope in doc_content, (
            f"Required scope '{tool_spec.required_scope}' for tool '{tool_name}' missing"
        )


def test_negative_style_zero_em_en_dashes_and_zero_buzzwords() -> None:
    """Verify zero em-dashes, en-dashes, and marketing buzzwords in wiki and docs."""
    files_to_audit: list[Path] = list(WIKI_DIR.glob("*.md"))
    arch_doc = REPO_ROOT / "docs" / "ARCHITECTURE.md"
    readme_doc = REPO_ROOT / "README.md"
    if arch_doc.is_file():
        files_to_audit.append(arch_doc)
    if readme_doc.is_file():
        files_to_audit.append(readme_doc)

    for doc_path in files_to_audit:
        text = doc_path.read_text(encoding="utf-8")

        # Em-dash (\u2014) and En-dash (\u2013) check
        assert "\u2014" not in text, f"Em-dash (\\u2014) found in {doc_path.name}"
        assert "\u2013" not in text, f"En-dash (\\u2013) found in {doc_path.name}"

        # Banned marketing buzzwords
        lower_text = text.lower()
        for buzzword in BANNED_BUZZWORDS:
            assert buzzword not in lower_text, (
                f"Banned marketing buzzword '{buzzword}' found in {doc_path.name}"
            )


def test_boundary_mermaid_diagram_syntax_and_quoting() -> None:
    """Verify all fenced mermaid blocks across wiki docs use supported headers and safe quoting."""
    mermaid_block_pattern = re.compile(r"```mermaid\n(.*?)\n```", re.DOTALL)
    supported_headers = (
        "flowchart TD",
        "flowchart LR",
        "flowchart TB",
        "flowchart RL",
        "graph TD",
        "graph LR",
        "sequenceDiagram",
        "stateDiagram-v2",
        "stateDiagram",
        "classDiagram",
        "erDiagram",
    )

    diagram_count = 0
    for doc_path in WIKI_DIR.glob("*.md"):
        content = doc_path.read_text(encoding="utf-8")
        blocks = mermaid_block_pattern.findall(content)
        for block in blocks:
            diagram_count += 1
            lines = [line.strip() for line in block.strip().splitlines() if line.strip()]
            assert len(lines) > 0, f"Empty mermaid block in {doc_path.name}"

            header = lines[0]
            header_valid = any(header.startswith(supp) for supp in supported_headers)
            assert header_valid, (
                f"Unsupported mermaid diagram header '{header}' in {doc_path.name}"
            )

            # Node labels with special characters like parentheses should be quoted
            # e.g. Node["Label (with parens)"]
            if header.startswith("flowchart") or header.startswith("graph"):
                for line in lines[1:]:
                    if "[" in line and "]" in line:
                        # Extract content inside [...]
                        bracket_content = line[line.find("[") + 1 : line.rfind("]")]
                        if "(" in bracket_content or ")" in bracket_content:
                            assert (
                                bracket_content.startswith('"')
                                and bracket_content.endswith('"')
                            ), (
                                f"Mermaid node label in {doc_path.name} with parentheses "
                                f"must be quoted in double quotes: {line}"
                            )

    assert diagram_count >= 3, (
        f"Expected at least 3 Mermaid diagrams across wiki, found {diagram_count}"
    )

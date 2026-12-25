"""The pages of a paper's PDF without what belongs to the page: its number, running titles and
footers (D343, D346). Read by `services/paper_structures.py`.

A line is left out only when its text is the same on half of the pages, or when a number in it
follows the page number. So "TS1", "TS2" and "TS3" at the tops of pages stay, and so do lines
that state a charge."""

import re
from collections import Counter
from collections.abc import Callable, Iterator

from chembook3d.services.paper_lines import coordinate

EDGE_LINES = 3  # lines at the top and foot of a page that may be its header or footer
SAME_OFFSET_PAGES = 3  # pages whose numbers must agree to be read as page numbers
TITLE_WITHIN = 15  # lines above atoms in which their title may stand

PAGE_LABEL = re.compile(
    r"(?:(?:Electronic\s+)?Support(?:ing|ary)\s+(?:Information|Material)s?\s*[-,|]?\s*"
    r"|(?:Electronic\s+)?Supplementary\s+(?:Information|Material)s?\s*[-,|]?\s*)?"
    r"(?:S|SI|Page)?\s*-?\s*[0-9]+(?:\s+of\s+[0-9]+)?",
    re.IGNORECASE,
)
_PAGE_NUMBER = re.compile(r"(?<![0-9])[0-9]{1,5}(?![0-9])")
_Key = tuple[str, int]  # a line with its number as "#", and by how much that is not the page's


def _filled(page: list[str]) -> list[int]:
    return [n for n, line in enumerate(page) if line.strip()]


def _edges(page: list[str]) -> list[int]:
    """Where the top and foot lines of a page are, blank lines left out."""
    filled = _filled(page)
    return sorted(set(filled[:EDGE_LINES] + filled[-EDGE_LINES:]))


def _keys(text: str, page: int) -> Iterator[_Key]:
    """One key per number in the line: equal on every page where that number follows the page's."""
    for match in _PAGE_NUMBER.finditer(text):
        yield text[: match.start()] + "#" + text[match.end() :], int(match.group()) - page


def _may_be_title(page: list[str], line: int) -> bool:
    """Whether atoms follow so soon that the line may name them."""
    below = [text for text in page[line + 1 :] if text.strip()]
    return any(coordinate(text) for text in below[:TITLE_WITHIN])


def _same_lines(pages: list[list[str]], keep: Callable[[str], bool]) -> set[str]:
    """The lines whose text is the same at the top or foot of half of the pages."""
    seen: Counter[str] = Counter()
    for page in pages:
        seen.update({page[n].strip() for n in _edges(page)})
    needed = max(SAME_OFFSET_PAGES, len(pages) // 2)
    return {text for text, count in seen.items() if count >= needed and not keep(text)}


def _following_keys(pages: list[list[str]]) -> set[_Key]:
    """The keys of the lines whose number follows the page number on enough pages: a page label
    anywhere, other text only where it cannot be the title of atoms."""
    labels: Counter[_Key] = Counter()
    texts: Counter[_Key] = Counter()
    for number, page in enumerate(pages, start=1):
        for n in _edges(page):
            text = page[n].strip()
            if PAGE_LABEL.fullmatch(text):
                labels.update(set(_keys(text, number)))
            elif not _may_be_title(page, n):
                texts.update(set(_keys(text, number)))
    found = {key for key, count in (labels + texts).items() if count >= SAME_OFFSET_PAGES}
    if len(pages) == 2:  # "S1" and "S2"; bare numbers could be anything
        found |= {key for key, count in labels.items() if count == 2 and key[0] != "#"}
    return found


def without_furniture(pages: list[list[str]], keep: Callable[[str], bool]) -> list[list[str]]:
    """The pages without their page numbers, running titles and outer blank lines. `keep` says
    of a line that it is never one, whatever other pages hold."""
    same, following = _same_lines(pages, keep), _following_keys(pages)
    cleaned = []
    for number, page in enumerate(pages, start=1):
        edges = _edges(page)
        furniture = set()
        for n in edges:
            text = page[n].strip()
            bare = text.isdecimal()
            follows = any(key in following for key in _keys(text, number))
            if text in same or (follows and (not bare or n in (edges[0], edges[-1]))):
                furniture.add(n)
        kept = [line for n, line in enumerate(page) if n not in furniture]
        cleaned.append("\n".join(kept).strip("\n").split("\n"))
    return cleaned

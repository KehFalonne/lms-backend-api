"""
Import lesson content from an external URL.

POST /api/v1/content/import-url/  { "url": "https://..." }
→ { "title": str, "html": str }

Fetches the page server-side, extracts the main article with trafilatura,
and returns semantic HTML the rich-text editor can ingest. Includes SSRF
protection: only http/https, public IPs only, bounded redirects/size/time.
"""

import ipaddress
import re
import socket
from urllib.parse import urljoin, urlparse

import requests
import trafilatura
from rest_framework import status
from rest_framework.views import APIView

from apps.accounts.permissions import IsAuthenticatedAndActive
from apps.common.responses import error_response, success_response

MAX_BYTES = 2_000_000
MAX_REDIRECTS = 3
TIMEOUT = 15
USER_AGENT = (
    "Mozilla/5.0 (compatible; GRACIOUS-LMS/1.0; +content-import)"
)


_VIDEO_HOSTS = (
    "youtube.com", "youtu.be", "vimeo.com", "dailymotion.com",
    "loom.com", "twitch.tv", "facebook.com", "tiktok.com",
)
_VIDEO_EXT = re.compile(r"\.(mp4|webm|mov|m4v|ogv)(\?|#|$)", re.IGNORECASE)
_AUDIO_EXT = re.compile(r"\.(mp3|wav|ogg|m4a|aac|flac)(\?|#|$)", re.IGNORECASE)


def _detect_media_type(url: str, content_type: str) -> str | None:
    """Guess the content type a URL represents, or None for articles."""
    parsed = urlparse(url)
    path = parsed.path.lower()
    host = parsed.netloc.lower()
    if path.endswith(".pdf") or "application/pdf" in content_type:
        return "PDF"
    if any(domain in host for domain in _VIDEO_HOSTS) or _VIDEO_EXT.search(url):
        return "VIDEO"
    if _AUDIO_EXT.search(url):
        return "AUDIO"
    return None


class _UnsafeUrl(Exception):
    pass


def _assert_public_url(url: str) -> str:
    """Validate scheme + resolve host to a public IP. Returns normalized URL."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise _UnsafeUrl("Only http and https URLs are supported.")
    host = parsed.hostname
    if not host:
        raise _UnsafeUrl("Invalid URL.")
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        raise _UnsafeUrl("Could not resolve the host.")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            raise _UnsafeUrl("That address is not allowed.")
    return url


def _fetch(url: str) -> requests.Response:
    current = _assert_public_url(url)
    for _ in range(MAX_REDIRECTS + 1):
        resp = requests.get(
            current,
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
            timeout=TIMEOUT,
            allow_redirects=False,
            stream=True,
        )
        if resp.is_redirect or resp.is_permanent_redirect:
            location = resp.headers.get("Location")
            resp.close()
            if not location:
                raise _UnsafeUrl("Redirect without a target.")
            current = _assert_public_url(urljoin(current, location))
            continue
        # Bound the download size
        chunks, total = [], 0
        for chunk in resp.iter_content(chunk_size=65536):
            total += len(chunk)
            if total > MAX_BYTES:
                resp.close()
                raise _UnsafeUrl("The page is too large to import.")
            chunks.append(chunk)
        resp._content = b"".join(chunks)
        return resp
    raise _UnsafeUrl("Too many redirects.")


_DROP_TAGS = {
    "script", "style", "nav", "header", "footer", "aside", "form",
    "noscript", "svg", "iframe", "template", "button", "select", "canvas",
}
_ALLOWED_TAGS = {
    "p", "br", "strong", "em", "u", "b", "i", "s", "strike",
    "h1", "h2", "h3", "h4", "h5", "h6",
    "ul", "ol", "li", "blockquote", "pre", "code", "a", "hr",
}
_TAG_RENAMES = {"b": "strong", "i": "em", "s": "u", "strike": "u"}
_HEADING_MAP = {"h4": "h3", "h5": "h3", "h6": "h3"}


def _unwrap(el) -> None:
    """Replace an element with its children (keeps the text content)."""
    parent = el.getparent()
    if parent is None:
        return
    idx = parent.index(el)
    for child in list(el):
        parent.insert(idx, child)
        idx += 1
    parent.remove(el)


def _clean_fragment(root) -> str:
    """Whitelist-clean a parsed fragment: unwrap disallowed tags, strip
    attributes (except safe links), normalize heading/inline aliases."""
    from lxml import html as lxml_html

    # Remove drop-tags entirely, unwrap everything not whitelisted
    for el in list(root.iter()):
        if not isinstance(el.tag, str):
            continue
        tag = el.tag.lower()
        if tag in _DROP_TAGS:
            parent = el.getparent()
            if parent is not None:
                parent.remove(el)
        elif tag not in _ALLOWED_TAGS:
            _unwrap(el)

    # Drop anchors with no text (icon-only share buttons etc.)
    for a in list(root.iter("a")):
        if not (a.text_content() or "").strip():
            _unwrap(a)

    # Second pass after unwrapping — attributes + tag normalization
    for el in list(root.iter()):
        if not isinstance(el.tag, str):
            continue
        tag = el.tag.lower()
        new_tag = _TAG_RENAMES.get(tag) or _HEADING_MAP.get(tag)
        if new_tag:
            el.tag = new_tag
        for attr in list(el.attrib):
            keep = (
                el.tag == "a"
                and attr == "href"
                and (el.get("href") or "").startswith(("http://", "https://"))
            )
            if not keep:
                del el.attrib[attr]

    return lxml_html.tostring(root, method="html", encoding="unicode")


def _dom_extract(content: bytes) -> str | None:
    """
    Fallback article extractor for pages trafilatura can't handle
    (unusual CMS markup, heavy JS shells). Picks the element with the
    most readable text and returns whitelist-cleaned inner HTML.
    """
    from lxml import html as lxml_html

    try:
        doc = lxml_html.fromstring(content)
    except Exception:
        return None

    candidates = doc.xpath(
        "//article|//main|//*[@role='main']"
        "|//*[contains(@class,'article-body')]"
        "|//*[contains(@class,'article__body')]"
        "|//*[contains(@class,'post-content')]"
        "|//*[contains(@class,'entry-content')]"
        "|//body"
    )
    if not candidates:
        return None

    # Prefer specific content containers (article, role=main, known content
    # classes) over generic main/body wrappers that include share widgets
    # and site chrome.
    specific = [
        el
        for el in candidates
        if el.tag == "article"
        or el.get("role") == "main"
        or any(
            cls in (el.get("class") or "")
            for cls in (
                "article-body",
                "article__body",
                "post-content",
                "entry-content",
            )
        )
    ]
    pool = specific or candidates
    best = max(pool, key=lambda el: len(el.text_content() or ""))
    if len((best.text_content() or "").strip()) < 200:
        return None

    # Detach the winner and clean it
    wrapper = lxml_html.Element("div")
    for child in list(best):
        wrapper.append(child)
    if best.text and best.text.strip():
        p = lxml_html.Element("p")
        p.text = best.text.strip()
        wrapper.insert(0, p)

    result = _clean_fragment(wrapper)
    return result if len(result) > 100 else None


class ImportUrlView(APIView):
    """POST /api/v1/content/import-url/ — lecturers/staff only."""

    permission_classes = [IsAuthenticatedAndActive]

    def _can_import(self, user) -> bool:
        return user.has_global_permission_code("content.manage")

    def post(self, request):
        if not self._can_import(request.user):
            return error_response("You cannot manage course content.", status_code=403)

        url = (request.data.get("url") or "").strip()
        if not url:
            return error_response("A URL is required.", status_code=400)

        try:
            resp = _fetch(url)
        except _UnsafeUrl as exc:
            return error_response(str(exc), status_code=400)
        except requests.RequestException:
            return error_response(
                "Could not fetch that page. Check the URL and try again.",
                status_code=502,
            )

        if resp.status_code != 200:
            return error_response(
                f"The page returned HTTP {resp.status_code}.", status_code=502
            )
        content_type = resp.headers.get("Content-Type", "")
        if "html" not in content_type and "text" not in content_type:
            # Direct media/PDF responses — hand back the detected type + URL
            # so the client can create the right content item.
            detected = _detect_media_type(url, content_type)
            if detected:
                return success_response(
                    data={
                        "title": "",
                        "html": "",
                        "detectedType": detected,
                        "url": url,
                    },
                    message="Media link detected.",
                )
            return error_response(
                "That URL does not return a readable web page.", status_code=400
            )

        # HTML page — check whether it's actually a media page (e.g. YouTube)
        detected = _detect_media_type(url, content_type)
        if detected in ("VIDEO", "AUDIO", "PDF"):
            return success_response(
                data={
                    "title": "",
                    "html": "",
                    "detectedType": detected,
                    "url": url,
                },
                message="Media link detected.",
            )

        extracted = trafilatura.extract(
            resp._content,
            url=url,
            output_format="html",
            include_comments=False,
            include_tables=True,
            favor_precision=True,
        )
        # trafilatura sometimes returns a thin sidebar instead of the article
        # (seen on nature.com). If the result has almost no text, try the
        # DOM-based extractor before giving up.
        if not extracted or len(re.sub(r"<[^>]+>", "", extracted).strip()) < 300:
            dom_html = _dom_extract(resp._content)
            if dom_html and (
                not extracted
                or len(re.sub(r"<[^>]+>", "", dom_html).strip())
                > len(re.sub(r"<[^>]+>", "", extracted).strip())
            ):
                extracted = dom_html
        if not extracted:
            # Fallback: some pages defeat extraction — return visible text as paragraphs
            text = trafilatura.extract(
                resp._content, url=url, output_format="txt", favor_precision=True
            )
            if not text:
                return error_response(
                    "No readable content found on that page. It may require "
                    "JavaScript or block automated access.",
                    status_code=422,
                )
            import html as html_lib
            import re as re_lib

            paragraphs = [
                f"<p>{html_lib.escape(p.strip())}</p>"
                for p in re_lib.split(r"\n\s*\n", text)
                if p.strip()
            ]
            extracted = "".join(paragraphs)

        metadata = trafilatura.extract_metadata(resp._content, default_url=url)
        title = getattr(metadata, "title", None) if metadata else None

        return success_response(
            data={
                "title": title or "",
                "html": extracted,
                "detectedType": "TEXT",
                "url": url,
            },
            message="Content imported.",
            status=status.HTTP_200_OK,
        )

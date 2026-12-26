import ipaddress
import json
import re
import socket
import string
from concurrent.futures import ThreadPoolExecutor, as_completed
from html import unescape
from html.parser import HTMLParser
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse, urlsplit, urlunparse
from urllib.request import (
    HTTPDefaultErrorHandler,
    HTTPErrorProcessor,
    HTTPHandler,
    HTTPRedirectHandler,
    HTTPSHandler,
    OpenerDirector,
    Request,
    urlopen,
)

_DEFAULT_URLOPEN = urlopen

INHIRE_API = "https://api.inhire.app/job-posts/public/pages"
GREENHOUSE_API = "https://boards-api.greenhouse.io/v1/boards"
GREENHOUSE_HOSTS = frozenset({
    "boards.greenhouse.io",
    "job-boards.greenhouse.io",
    "boards.eu.greenhouse.io",
    "job-boards.eu.greenhouse.io",
})
GREENHOUSE_BOARD_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_SENSITIVE_CROSS_ORIGIN_HEADERS = frozenset({
    "authorization",
    "cookie",
    "proxy-authorization",
    "x-tenant",
    "x-inhire-client",
})
_ERROR_URL_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^\s'\"<>)\],;]+)")
_UNCLOSED_LT_RE = re.compile(r"<(?=[^<>]*(?:<|$))")
DEAD_HTTP_CODES = {404, 410}
DEAD_LIVENESS_STATUSES = {"dead_http_404", "dead_soft_404"}
MIN_DESCRIPTION_CHARS = 120
CLOSED_JOB_STATUSES = {
    "closed", "archived", "cancelled", "canceled", "expired",
    "inactive", "filled", "paused", "draft", "unpublished",
    "encerrada", "encerrado", "finalizada", "finalizado",
    "cancelada", "cancelado", "inativa", "inativo", "expirada", "expirado",
}

SOFT_404_PATTERNS = [
    re.compile(r"\b(?:esta|essa|a)?\s*vaga\s+n[aã]o\s+est[aá]\s+mais\s+dispon[ií]vel(?:\s+para\s+candidaturas)?", re.I),
    re.compile(r"\b(?:esta|essa|a)?\s*vaga\s+(?:foi\s+)?(?:encerrada|cancelada|preenchida|finalizada|removida)\b", re.I),
    re.compile(r"\b(?:esta|essa|a)?\s*vaga\s+(?:est[aá]\s+)?indispon[ií]vel\b", re.I),
    re.compile(r"\b(?:esta|essa|a)?\s*vaga\s+(?:n[aã]o\s+(?:foi\s+)?encontrada|n[aã]o\s+existe(?:\s+mais)?)\b", re.I),
    re.compile(r"\b(?:esta|essa|a)?\s*vaga\s+(?:expirou|(?:est[aá]\s+)?expirada)\b", re.I),
    re.compile(r"\bn[aã]o\s+encontramos\s+(?:esta|essa|a)\s+vaga\b", re.I),
    re.compile(r"\b(?:esta|essa|a)\s+oportunidade\s+(?:foi\s+encerrada|n[aã]o\s+est[aá]\s+mais\s+dispon[ií]vel|expirou)\b", re.I),
    re.compile(r"\bn[aã]o\s+est[aá]\s+mais\s+(?:aceitando|recebendo)(?:\s+(?:novas\s+)?(?:candidaturas|inscri[cç][oõ]es|curr[ií]culos))?\b", re.I),
    re.compile(r"\bn[aã]o\s+aceita\s+mais\s+(?:candidaturas|inscri[cç][oõ]es)\b", re.I),
    re.compile(r"\b(?:candidaturas|inscri[cç][oõ]es)\s+(?:est[aã]o\s+)?encerradas\b", re.I),
    re.compile(r"\bprocesso\s+seletivo\s+(?:foi\s+)?encerrado\b", re.I),
    re.compile(r"\bno\s+longer\s+accepting\s+applications\b", re.I),
    re.compile(r"\bapplications?\s+(?:are|is)\s+(?:now\s+)?closed\b", re.I),
    re.compile(
        r"\b(?:this\s+)?(?:job|position|role|opening|vacancy|posting)\s+"
        r"(?:is\s+no\s+longer\s+(?:available|open|active|accepting(?:\s+applications)?)"
        r"|has\s+(?:expired|been\s+closed|been\s+filled|been\s+removed)"
        r"|was\s+not\s+found|could\s+not\s+be\s+found|is\s+(?:closed|expired|unavailable))\b",
        re.I,
    ),
    re.compile(r"\b(?:job|vacancy|position)\s+not\s+found\b", re.I),
    re.compile(r"\bthe\s+job\s+you\s+(?:were|are)\s+looking\s+for\s+(?:was\s+not\s+found|is\s+no\s+longer)\b", re.I),
]

NEXT_DATA_RE = re.compile(
    r"<script\b[^<>]*\bid=[\"']__NEXT_DATA__[\"'][^<>]*>(.*?)</script>",
    re.I | re.S,
)
JSON_LD_SCRIPT_RE = re.compile(
    r"<script\b[^<>]*\btype=[\"']application/ld\+json[\"'][^<>]*>(.*?)</script>",
    re.I | re.S,
)
_NEXT_DATA_ATTR_RE = re.compile(r"\bid\s*=\s*[\"']__NEXT_DATA__[\"']", re.I)
_JSON_LD_ATTR_RE = re.compile(r"\btype\s*=\s*[\"']application/ld\+json(?:\s*;[^\"']*)?[\"']", re.I)

BASIC_SKIP_TAGS = {"script", "style", "noscript", "svg", "template"}
NOISE_SKIP_TAGS = BASIC_SKIP_TAGS | {"nav", "header", "footer", "aside", "form", "button"}
VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}
BLOCK_TAGS = {
    "address", "article", "blockquote", "br", "dd", "div", "dl", "dt",
    "h1", "h2", "h3", "h4", "h5", "h6", "hr", "li", "main", "ol", "p",
    "pre", "section", "table", "td", "th", "tr", "ul",
}

NOISE_CONTAINER_TAGS = {"div", "section", "ul", "ol", "dialog"}
NOISE_ARIA_ROLES = {"navigation", "banner", "contentinfo", "complementary"}
NOISE_CONTAINER_ATTR_RE = re.compile(
    r"(?:^|[\s_-])("
    r"onetrust|"
    r"cookies?[-_\s]?(?:banner|consent|notice|bar|modal|popup|box|policy|preferences|overlay)|"
    r"(?:lgpd|gdpr|consent)[-_\s]?(?:banner|notice|modal|bar)|"
    r"vagas?[-_\s]?(?:relacionadas?|similares?|semelhantes?|sugeridas?|recomendadas?)|"
    r"outras?[-_\s]?(?:vagas?|oportunidades?)|"
    r"(?:related|similar|other|recommended|suggested|more)[-_\s]?(?:jobs?|positions?|openings?|opportunities)|"
    r"job[-_\s]?recommendations?|"
    r"(?:share[-_\s]?buttons?|social[-_\s]?share|breadcrumbs?)"
    r")(?:$|[\s_-])",
    re.I,
)

TRAILING_SECTION_PATTERNS = [
    re.compile(r"^\s*vagas\s+(?:relacionadas|similares|semelhantes|sugeridas|recomendadas)\b", re.I),
    re.compile(r"^\s*outras\s+(?:vagas|oportunidades)(?:\s+(?:em\s+aberto|na\s+empresa|dispon[ií]veis))?\b", re.I),
    re.compile(r"^\s*veja\s+(?:tamb[eé]m\s+)?outras\s+vagas\b", re.I),
    re.compile(r"^\s*talvez\s+voc[eê]\s+(?:tamb[eé]m\s+)?goste\b", re.I),
    re.compile(r"^\s*(?:related|similar|recommended|suggested|other)\s+(?:jobs|positions|openings|opportunities)\b", re.I),
    re.compile(r"^\s*more\s+jobs\s+(?:at|from)\b", re.I),
]

_PRIVACY_LINE_PATTERN = re.compile(
    r"ao\s+clicar[^.!\n]{0,200}pol[ií]tica\s+de\s+privacidade(?:\s+do\s+compleo)?",
    re.I,
)
_COMPLEO_PRIVACY_LINE_PATTERN = re.compile(r"pol[ií]tica\s+de\s+privacidade\s+do\s+compleo", re.I)
_PRIVACY_INLINE_PATTERN = re.compile(
    r"ao\s+clicar[^.!\n]{0,200}pol[ií]tica\s+de\s+privacidade(?:\s+do\s+compleo)?[^.!\n]{0,200}\.?",
    re.I,
)
_PRIVACY_GUARDED_PATTERNS = frozenset({
    _PRIVACY_LINE_PATTERN,
    _COMPLEO_PRIVACY_LINE_PATTERN,
    _PRIVACY_INLINE_PATTERN,
})

BOILERPLATE_LINE_PATTERNS = [
    re.compile(r"^\s*trabalhe\s+conosco\b.*$", re.I),
    re.compile(r"^\s*(?:ver\s+)?todas\s+as\s+vagas\b.*$", re.I),
    re.compile(r"^\s*voltar\s+para\s+(?:as\s+)?vagas\b.*$", re.I),
    re.compile(r"^\s*candidatar-?(?:me|se)(?:\s+agora|\s+para\s+esta\s+vaga)?\s*$", re.I),
    re.compile(r"^\s*apply(?:\s+now|\s+for\s+this\s+job)?\s*$", re.I),
    re.compile(r"^\s*compartilhe(?:\s+esta\s+vaga)?\s*:.*$", re.I),
    re.compile(r"^\s*compartilhar(?:\s+vaga)?\s*:?.*$", re.I),
    _PRIVACY_LINE_PATTERN,
    _COMPLEO_PRIVACY_LINE_PATTERN,
    re.compile(r"(?:n[oó]s\s+)?(?:utilizamos|usamos)\s+cookies\b", re.I),
    re.compile(r"este\s+site\s+(?:utiliza|usa)\s+cookies\b", re.I),
    re.compile(r"\b(?:aceitar|rejeitar|gerenciar)\s+(?:todos\s+os\s+|prefer[eê]ncias\s+de\s+)?cookies\b", re.I),
    re.compile(r"\bwe\s+use\s+cookies\b|\baccept\s+all\s+cookies\b", re.I),
]

BOILERPLATE_INLINE_PATTERNS = [
    _PRIVACY_INLINE_PATTERN,
    re.compile(r"\bcandidatar-?(?:me|se)\s+agora\b", re.I),
    re.compile(r"\bcompartilhe\s*:\s*(?:linkedin|whatsapp|facebook|twitter|x|e-?mail|\s|\|)*", re.I),
]


def _is_noise_container(tag_lower, attrs):
    if tag_lower not in NOISE_CONTAINER_TAGS:
        return False
    for key, val in attrs:
        if not val:
            continue
        k = key.lower()
        v = str(val).strip()
        if k == "role" and v.lower() in NOISE_ARIA_ROLES:
            return True
        if k in {"id", "class", "aria-label", "data-testid", "data-component", "data-section"}:
            if NOISE_CONTAINER_ATTR_RE.search(v):
                return True
    return False


class VisibleTextParser(HTMLParser):
    def __init__(self, skip_tags=None, preserve_lines=False, skip_noise_containers=True):
        super().__init__(convert_charrefs=True)
        self.skip_tags = set(skip_tags) if skip_tags is not None else set(NOISE_SKIP_TAGS)
        self.preserve_lines = preserve_lines
        self.skip_noise_containers = skip_noise_containers
        self._skip_stack = []
        self.parts = []

    @property
    def skip(self):
        return len(self._skip_stack)

    def handle_starttag(self, tag, attrs):
        tag_lower = tag.lower()
        if self._skip_stack:
            if tag_lower not in VOID_TAGS:
                self._skip_stack.append(tag_lower)
            return
        if tag_lower in self.skip_tags and tag_lower not in VOID_TAGS:
            self._skip_stack.append(tag_lower)
            return
        if self.skip_noise_containers and _is_noise_container(tag_lower, attrs):
            self._skip_stack.append(tag_lower)
            return
        if self.preserve_lines and tag_lower in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_startendtag(self, tag, attrs):
        tag_lower = tag.lower()
        if not self._skip_stack and self.preserve_lines and tag_lower in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        tag_lower = tag.lower()
        if self._skip_stack:
            for idx in range(len(self._skip_stack) - 1, -1, -1):
                if self._skip_stack[idx] == tag_lower:
                    del self._skip_stack[idx:]
                    break
            return
        if self.preserve_lines and tag_lower in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip_stack:
            value = re.sub(r"\s+", " ", data).strip()
            if len(value) >= 2:
                self.parts.append(value)


def _safe_close(obj):
    close_fn = getattr(obj, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception:
            pass


def _sanitize_error_text(raw_text, max_len=180):
    def _strip_url_sensitive(match):
        full = match.group(0)
        try:
            parts = urlsplit(full)
        except ValueError:
            return match.group(1) + "<redacted>"
        host = parts.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        try:
            port = parts.port
        except ValueError:
            port = None
        netloc = f"{host}:{port}" if (host and port is not None) else host
        path = parts.path or ""
        return f"{parts.scheme}://{netloc}{path}"

    cleaned = _ERROR_URL_RE.sub(_strip_url_sensitive, str(raw_text or ""))
    return " ".join(cleaned.split())[:max_len]


def _is_public_ip(ip_str):
    cleaned = str(ip_str or "").split("%", 1)[0].strip()
    try:
        addr = ipaddress.ip_address(cleaned)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return bool(
        addr.is_global
        and not addr.is_loopback
        and not addr.is_private
        and not addr.is_link_local
        and not addr.is_multicast
        and not addr.is_reserved
        and not addr.is_unspecified
    )


def _origin_key(url):
    parsed = urlparse(str(url or ""))
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port is None:
        if scheme == "https":
            port = 443
        elif scheme == "http":
            port = 80
    return (scheme, host, port)


def validate_public_url(url):
    if not isinstance(url, str) or not url.strip():
        raise ValueError("Unsafe URL/IP blocked: empty URL")
    if any(ord(ch) < 32 for ch in url):
        raise ValueError("Unsafe URL/IP blocked: control characters not allowed")
    try:
        parsed = urlparse(url)
    except ValueError as exc:
        raise ValueError("Unsafe URL/IP blocked: malformed URL") from exc

    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise ValueError(f"Unsafe URL/IP blocked: scheme '{scheme}' not allowed")

    hostname = (parsed.hostname or "").strip()
    if not hostname:
        raise ValueError("Unsafe URL/IP blocked: missing host")

    host_lower = hostname.lower()
    if host_lower in {"localhost", "localhost.localdomain"} or host_lower.endswith(".localhost"):
        raise ValueError("Unsafe URL/IP blocked: localhost is not allowed")

    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise ValueError("Unsafe URL/IP blocked: invalid port") from exc

    ip_literal_candidate = hostname.split("%", 1)[0]
    try:
        ipaddress.ip_address(ip_literal_candidate)
    except ValueError:
        pass
    else:
        if not _is_public_ip(ip_literal_candidate):
            raise ValueError("Unsafe URL/IP blocked: non-global IP literal")
        return url

    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError("Unsafe URL/IP blocked: DNS resolution failed") from exc

    if not infos:
        raise ValueError("Unsafe URL/IP blocked: host resolved to no addresses")

    for info in infos:
        sockaddr = info[4]
        if not sockaddr or not _is_public_ip(sockaddr[0]):
            raise ValueError("Unsafe URL/IP blocked: host resolves to non-global IP")

    return url


class _SafeRedirectHandler(HTTPRedirectHandler):
    def __init__(self, max_redirects=5):
        super().__init__()
        self.max_redirects = max(0, int(max_redirects))
        self.max_redirections = self.max_redirects

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        method = req.get_method()
        if not (
            (code in (301, 302, 303, 307, 308) and method in ("GET", "HEAD"))
            or (code in (301, 302, 303) and method == "POST")
        ):
            raise HTTPError(req.full_url, code, msg, headers, fp)

        newurl = newurl.replace(" ", "%20")
        validate_public_url(newurl)

        cross_origin = _origin_key(req.full_url) != _origin_key(newurl)
        excluded = {"content-length", "content-type"}
        if cross_origin:
            excluded |= _SENSITIVE_CROSS_ORIGIN_HEADERS

        newheaders = {
            k: v for k, v in req.headers.items()
            if k.lower() not in excluded
        }
        return Request(
            newurl,
            headers=newheaders,
            origin_req_host=req.origin_req_host,
            unverifiable=True,
        )

    def http_error_302(self, req, fp, code, msg, headers):
        if "location" in headers:
            newurl = headers["location"]
        elif "uri" in headers:
            newurl = headers["uri"]
        else:
            return None

        urlparts = urlparse(newurl)
        if (urlparts.scheme or "").lower() not in ("http", "https", ""):
            _safe_close(fp)
            raise ValueError(f"Unsafe URL/IP blocked: redirect scheme '{urlparts.scheme}' not allowed")

        if not urlparts.path and urlparts.netloc:
            urlparts = list(urlparts)
            urlparts[2] = "/"
        newurl = urlunparse(urlparts)
        newurl = quote(newurl, encoding="iso-8859-1", safe=string.punctuation)
        newurl = urljoin(req.full_url, newurl)

        hops = int(getattr(req, "_safe_redirect_hops", 0))
        if hops >= self.max_redirects:
            _safe_close(fp)
            raise HTTPError(
                req.full_url,
                code,
                f"Max redirects ({self.max_redirects}) exceeded: {msg}",
                headers,
                None,
            )

        try:
            new = self.redirect_request(req, fp, code, msg, headers, newurl)
        except Exception:
            _safe_close(fp)
            raise

        if new is None:
            return None

        new._safe_redirect_hops = hops + 1
        # Nunca ler corpo ilimitado em redirect; apenas fechar o socket anterior.
        _safe_close(fp)
        return self.parent.open(new, timeout=getattr(req, "timeout", None))

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _build_safe_opener(max_redirects=5):
    opener = OpenerDirector()
    for handler in (
        HTTPHandler(),
        HTTPSHandler(),
        _SafeRedirectHandler(max_redirects=max_redirects),
        HTTPDefaultErrorHandler(),
        HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener


def safe_urlopen(req_or_url, timeout=10, max_redirects=5):
    url = req_or_url.full_url if isinstance(req_or_url, Request) else str(req_or_url or "")
    validate_public_url(url)
    req = req_or_url if isinstance(req_or_url, Request) else Request(url)
    if urlopen is not _DEFAULT_URLOPEN:
        return urlopen(req, timeout=timeout)
    opener = _build_safe_opener(max_redirects=max_redirects)
    return opener.open(req, timeout=timeout)


def _iter_script_blocks(html_text):
    lower = html_text.lower()
    pos = 0
    length = len(html_text)
    while pos < length:
        start = lower.find("<script", pos)
        if start == -1:
            break
        after_tag = start + 7
        if after_tag < length and (lower[after_tag].isalnum() or lower[after_tag] in {"_", "-"}):
            pos = after_tag
            continue
        gt = lower.find(">", after_tag)
        if gt == -1:
            break
        next_lt = lower.find("<", after_tag, gt)
        if next_lt != -1:
            pos = next_lt
            continue
        attrs_raw = html_text[after_tag:gt]
        end = lower.find("</script", gt + 1)
        if end == -1:
            break
        close_gt = lower.find(">", end + 8)
        yield attrs_raw, html_text[gt + 1:end]
        pos = (close_gt + 1) if close_gt != -1 else (end + 8)


def _sanitize_unclosed_tags_for_parser(html_text):
    raw = str(html_text)
    if "<" not in raw:
        return raw
    return _UNCLOSED_LT_RE.sub("&lt;", raw)


def _strip_boilerplate_lines(lines):
    kept = []
    for raw_line in lines:
        line = re.sub(r"\s+", " ", raw_line).strip()
        if len(line) < 2:
            continue
        if len(line) <= 80 and any(pattern.search(line) for pattern in TRAILING_SECTION_PATTERNS):
            break
        has_privacy = "privacidade" in line.lower()
        is_boilerplate = False
        for pattern in BOILERPLATE_LINE_PATTERNS:
            if pattern in _PRIVACY_GUARDED_PATTERNS and not has_privacy:
                continue
            if pattern.search(line):
                is_boilerplate = True
                break
        if is_boilerplate:
            continue
        for pattern in BOILERPLATE_INLINE_PATTERNS:
            if pattern in _PRIVACY_GUARDED_PATTERNS and not has_privacy:
                continue
            line = pattern.sub(" ", line)
        line = re.sub(r"\s+", " ", line).strip()
        if len(line) >= 2:
            kept.append(line)
    return kept


def clean_html_text(html_text):
    if not html_text:
        return ""
    safe_html = _sanitize_unclosed_tags_for_parser(html_text)
    parser = VisibleTextParser(skip_tags=NOISE_SKIP_TAGS, preserve_lines=True)
    try:
        parser.feed(safe_html)
        parser.close()
        raw_lines = "".join(
            part if part == "\n" else f" {part}"
            for part in parser.parts
        ).splitlines()
    except Exception:
        raw_lines = re.sub(r"<[^<>]+>", "\n", safe_html).splitlines()
    cleaned_lines = _strip_boilerplate_lines(raw_lines)
    text = " ".join(cleaned_lines)
    return re.sub(r"\s+", " ", unescape(text)).strip()


def strip_html(value):
    if not value:
        return ""
    return clean_html_text(value)


def _extract_visible_text_for_liveness(html_text):
    safe_html = _sanitize_unclosed_tags_for_parser(html_text)
    parser = VisibleTextParser(
        skip_tags=BASIC_SKIP_TAGS,
        preserve_lines=False,
        skip_noise_containers=False,
    )
    try:
        parser.feed(safe_html)
        parser.close()
        text = " ".join(parser.parts)
    except Exception:
        text = re.sub(r"<[^<>]+>", " ", safe_html)
    return re.sub(r"\s+", " ", unescape(text)).strip()


def _detect_closed_json_status(data):
    if not isinstance(data, dict):
        return ""
    status_val = data.get("status")
    if status_val in DEAD_HTTP_CODES:
        return f"status={status_val}"
    if isinstance(status_val, str) and status_val.strip().lower() in CLOSED_JOB_STATUSES:
        return f"status={status_val.strip()}"
    for flag in ("isActive", "active", "isPublished", "published"):
        if data.get(flag) is False:
            return f"{flag}=false"
    return ""


def detect_soft_404(body, url=""):
    if not body:
        return False, ""
    raw = str(body)

    # 1. Inspect visible rendered text (strips <script>/<style> so JS i18n bundles never trigger false positives)
    visible = _extract_visible_text_for_liveness(raw)
    if visible:
        for pattern in SOFT_404_PATTERNS:
            match = pattern.search(visible)
            if match:
                return True, match.group(0).strip()

    # 2. Inspect Next.js __NEXT_DATA__ job state (e.g. Gupy closed/unpublished pages)
    raw_lower = raw.lower()
    if "__next_data__" in raw_lower and "</script" in raw_lower:
        for attrs_raw, script_body in _iter_script_blocks(raw):
            if not _NEXT_DATA_ATTR_RE.search(attrs_raw):
                continue
            try:
                next_data = json.loads(unescape(script_body).strip())
                page_props = (next_data.get("props") or {}).get("pageProps") or {}
                if isinstance(page_props, dict):
                    for key in ("job", "vacancy", "jobPosting", "opportunity"):
                        obj = page_props.get(key)
                        span = _detect_closed_json_status(obj)
                        if span:
                            return True, span
                    span = _detect_closed_json_status(page_props)
                    if span:
                        return True, span
            except (json.JSONDecodeError, AttributeError):
                pass
            break

    # 3. Inspect raw JSON payload if body is pure JSON
    stripped = raw.lstrip()
    if stripped.startswith("{"):
        try:
            parsed_json = json.loads(stripped)
            if isinstance(parsed_json, dict):
                span = _detect_closed_json_status(parsed_json)
                if span:
                    return True, span
                for key in ("job", "vacancy", "data"):
                    span = _detect_closed_json_status(parsed_json.get(key))
                    if span:
                        return True, span
        except json.JSONDecodeError:
            pass

    return False, ""


def walk_jobposting(value):
    if isinstance(value, list):
        for item in value:
            found = walk_jobposting(item)
            if found:
                return found
        return None
    if not isinstance(value, dict):
        return None
    kind = value.get("@type")
    kinds = kind if isinstance(kind, list) else [kind]
    if any(str(x).lower() == "jobposting" for x in kinds if x):
        return value
    graph = value.get("@graph")
    if graph:
        found = walk_jobposting(graph)
        if found:
            return found
    for child in value.values():
        if isinstance(child, (dict, list)):
            found = walk_jobposting(child)
            if found:
                return found
    return None


def posting_text(posting):
    fields = [
        posting.get("description"), posting.get("responsibilities"),
        posting.get("qualifications"), posting.get("skills"),
        posting.get("experienceRequirements"), posting.get("educationRequirements"),
    ]
    return strip_html(" ".join(str(x) for x in fields if x))


def _iter_jsonld_jobpostings(html_text):
    raw_html = str(html_text or "")
    html_lower = raw_html.lower()
    if "application/ld+json" not in html_lower or "</script" not in html_lower:
        return
    for attrs_raw, script_body in _iter_script_blocks(raw_html):
        if not _JSON_LD_ATTR_RE.search(attrs_raw):
            continue
        raw = unescape(script_body).strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        posting = walk_jobposting(data)
        if posting:
            yield posting


def extract_description_from_html(html_text):
    raw_html = str(html_text or "")
    for posting in _iter_jsonld_jobpostings(raw_html):
        description = posting_text(posting)
        if len(description) >= MIN_DESCRIPTION_CHARS:
            return description[:30000], "json-ld"

    visible = clean_html_text(raw_html)
    if len(visible) >= 700 or (re.search(r"<main\b", raw_html, re.I) and len(visible) >= 250):
        return visible[:30000], "html-text"
    return "", ""


def _clean_meta_text(raw_value, max_len=240):
    if not raw_value:
        return ""
    cleaned = re.sub(r"\s+", " ", strip_html(str(raw_value))).strip()
    return cleaned[:max_len].strip()


def _normalize_work_model_value(raw_value):
    text = str(raw_value or "").strip().lower()
    if not text:
        return ""
    if any(tok in text for tok in ("hibrid", "híbrid", "hybrid")):
        return "hybrid"
    if any(tok in text for tok in ("onsite", "on-site", "on_site", "presencial", "in-office", "in_office")):
        return "onsite"
    if any(tok in text for tok in ("remote", "remoto", "remota", "telecommute", "home-office", "home office", "home_office", "anywhere")):
        return "remote"
    return _clean_meta_text(raw_value, max_len=80)


def _extract_jobposting_location(posting):
    if not isinstance(posting, dict):
        return ""
    job_loc = posting.get("jobLocation")
    entries = job_loc if isinstance(job_loc, list) else ([job_loc] if job_loc is not None else [])
    for entry in entries:
        if isinstance(entry, dict):
            addr = entry.get("address")
            if isinstance(addr, dict):
                parts = [
                    _clean_meta_text(addr.get(k), max_len=100)
                    for k in ("addressLocality", "addressRegion", "addressCountry")
                    if _clean_meta_text(addr.get(k), max_len=100)
                ]
                if parts:
                    return ", ".join(parts)[:240]
            if entry.get("name"):
                return _clean_meta_text(entry["name"])
        elif isinstance(entry, str) and entry.strip():
            return _clean_meta_text(entry)
    return ""


def _extract_jobposting_metadata(posting):
    if not isinstance(posting, dict):
        return "", ""
    raw_type = str(posting.get("jobLocationType") or "").strip()
    work_model = _normalize_work_model_value(raw_type)
    location = _extract_jobposting_location(posting)
    return work_model, location


_HTML_HEADER_HYBRID_RE = re.compile(r"\b(?:h[ií]brid[oa]|hybrid)\b", re.I)
_HTML_HEADER_ONSITE_RE = re.compile(r"\b(?:presencial|on[\s_-]?site|in[\s_-]?office)\b", re.I)
_HTML_HEADER_HYBRID_TECH_RE = re.compile(
    r"\b(?:hybrid\s+(?:cloud|infra|it|multi[\s-]?cloud|ai|data|architecture)"
    r"|(?:nuvem|arquitetura|infraestrutura|ambiente|rede|sistema|banco|dados|solu[cç][aã]o|modelo\s+de\s+dados)\s+h[ií]brid[oa])\b",
    re.I,
)
_HTML_HEADER_NEGATED_RE = re.compile(r"\b(?:nao|não|sem|not)\s+(?:e\s+|ser\s+)?(?:h[ií]brid[oa]|hybrid|presencial)\b", re.I)


def _extract_header_window_html(raw_html):
    lower = raw_html.lower()
    main_pos = lower.find("<main")
    if main_pos != -1:
        tag_end = lower.find(">", main_pos)
        content_start = (tag_end + 1) if tag_end != -1 else main_pos
        main_end = lower.find("</main>", content_start)
        if main_end != -1:
            return raw_html[content_start:min(main_end, content_start + 25000)]
        return raw_html[content_start:content_start + 25000]
    body_pos = lower.find("<body")
    if body_pos != -1:
        tag_end = lower.find(">", body_pos)
        content_start = (tag_end + 1) if tag_end != -1 else body_pos
        return raw_html[content_start:content_start + 25000]
    return raw_html[:25000]


def _extract_html_job_metadata(html_text):
    raw_html = str(html_text or "")
    work_model = ""
    location = ""
    for posting in _iter_jsonld_jobpostings(raw_html):
        work_model, location = _extract_jobposting_metadata(posting)
        if work_model or location:
            break

    if not work_model:
        header_source = _extract_header_window_html(raw_html)
        header_visible = clean_html_text(header_source)[:360]
        if header_visible and not _HTML_HEADER_NEGATED_RE.search(header_visible):
            cleaned_header = _HTML_HEADER_HYBRID_TECH_RE.sub(" ", header_visible)
            if _HTML_HEADER_HYBRID_RE.search(cleaned_header):
                work_model = "hybrid"
            elif _HTML_HEADER_ONSITE_RE.search(cleaned_header):
                work_model = "onsite"

    return work_model, location


def parse_inhire_url(url):
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return None
    if (parsed.scheme or "").lower() not in {"http", "https"}:
        return None
    host = (parsed.hostname or "").lower()
    match = re.fullmatch(r"([a-z0-9-]+)\.inhire\.app", host)
    if not match:
        return None
    parts = [unquote(p) for p in parsed.path.split("/") if p]
    vagas_idx = next((idx for idx, part in enumerate(parts) if part.lower() == "vagas"), -1)
    if vagas_idx == -1 or vagas_idx + 1 >= len(parts):
        return None
    tenant = match.group(1)
    job_id = parts[vagas_idx + 1]
    if job_id in {".", ".."} or ".." in job_id or not re.fullmatch(r"[A-Za-z0-9._:-]{4,120}", job_id):
        return None
    return tenant, job_id


def parse_greenhouse_url(url):
    if not url:
        return None
    parsed = urlparse(str(url))
    host = (parsed.hostname or "").lower()
    if host not in GREENHOUSE_HOSTS:
        return None
    parts = [unquote(p) for p in parsed.path.split("/") if p]
    board = ""
    job_id = ""
    if len(parts) >= 3 and parts[1].lower() == "jobs":
        board, job_id = parts[0], parts[2]
    elif len(parts) >= 2 and parts[0].lower() == "embed" and parts[1].lower() == "job_app":
        qs = parse_qs(parsed.query)
        board = (qs.get("for") or [""])[0]
        job_id = (qs.get("token") or [""])[0]
    else:
        return None
    if board in {".", ".."} or ".." in board or not GREENHOUSE_BOARD_RE.fullmatch(board):
        return None
    if not re.fullmatch(r"\d{1,20}", job_id):
        return None
    return board, job_id


def extract_inhire_description(detail):
    if not isinstance(detail, dict):
        return ""
    fields = [
        detail.get("description"), detail.get("responsibilities"), detail.get("requirements"),
        detail.get("qualifications"), detail.get("skills"), detail.get("benefits"),
    ]
    description = strip_html(" ".join(str(x) for x in fields if x))
    return description[:30000] if len(description) >= MIN_DESCRIPTION_CHARS else ""


def extract_greenhouse_description(detail):
    if not isinstance(detail, dict):
        return ""
    raw_content = detail.get("content") or ""
    if not raw_content:
        return ""
    decoded_html = unescape(str(raw_content))
    description = clean_html_text(decoded_html)
    return description[:30000] if len(description) >= MIN_DESCRIPTION_CHARS else ""


def _extract_greenhouse_location(detail):
    if not isinstance(detail, dict):
        return ""
    loc = detail.get("location")
    if isinstance(loc, dict):
        return str(loc.get("name") or "").strip()
    return str(loc or "").strip()


def _response_status(response):
    status = getattr(response, "status", None)
    if status is None and hasattr(response, "getcode"):
        status = response.getcode()
    try:
        return int(status) if status is not None else 200
    except (TypeError, ValueError):
        return 200


def _make_fetch_result(
    status="not_available",
    method="",
    error="",
    description="",
    http_status=None,
    liveness_status="unknown",
    liveness_span="",
    liveness_reason="",
    location=None,
    work_model=None,
    location_complement=None,
):
    if liveness_status == "alive":
        is_active = True
    elif liveness_status in DEAD_LIVENESS_STATUSES:
        is_active = False
    else:
        is_active = None
    result = {
        "status": status,
        "method": method,
        "error": error,
        "description": description,
        "http_status": http_status,
        "liveness_status": liveness_status,
        "liveness_span": liveness_span,
        "is_active": is_active,
        "liveness_reason": liveness_reason,
    }
    if location is not None:
        result["location"] = location
    if work_model is not None:
        result["work_model"] = work_model
    if location_complement is not None:
        result["location_complement"] = location_complement
    return result


def _http_error_result(exc, method="", location=None):
    code = getattr(exc, "code", None)
    try:
        code = int(code) if code is not None else None
    except (TypeError, ValueError):
        code = None
    reason = _sanitize_error_text(str(getattr(exc, "reason", "") or "").strip())
    if code in DEAD_HTTP_CODES:
        span = f"HTTP {code}"
        error = f"{span}: {reason}" if reason else span
        return _make_fetch_result(
            status="closed_http_404",
            method=method,
            error=error[:180],
            description="",
            http_status=code,
            liveness_status="dead_http_404",
            liveness_span=span,
            liveness_reason=span,
            location=location,
        )
    return _make_fetch_result(
        status="error",
        method=method,
        error=f"{type(exc).__name__}: {_sanitize_error_text(exc)}",
        description="",
        http_status=code,
        liveness_status="unknown",
        liveness_span="",
        liveness_reason=f"HTTP {code}" if code is not None else type(exc).__name__,
        location=location,
    )


def fetch_greenhouse_description(url, timeout=10, max_bytes=2500000):
    parsed = parse_greenhouse_url(url)
    if not parsed:
        return None
    board, job_id = parsed
    endpoint = f"{GREENHOUSE_API}/{board}/jobs/{job_id}?content=true"
    req = Request(endpoint, headers={
        "Accept": "application/json",
        "User-Agent": "AgenteVagasEdson/3.0",
    })
    try:
        with safe_urlopen(req, timeout=timeout) as response:
            http_status = _response_status(response)
            payload = response.read(max_bytes + 1)[:max_bytes]
        detail = json.loads(payload.decode("utf-8-sig", errors="replace"))
        closed_span = _detect_closed_json_status(detail)
        if closed_span:
            return _make_fetch_result(
                status="closed_soft_404",
                method="greenhouse-api",
                error=f"vaga encerrada ({closed_span})",
                description="",
                http_status=http_status,
                liveness_status="dead_soft_404",
                liveness_span=closed_span,
                liveness_reason=f"greenhouse_status: {closed_span}",
                location=_extract_greenhouse_location(detail),
            )
        description = extract_greenhouse_description(detail)
        location = _extract_greenhouse_location(detail)
        if description:
            return _make_fetch_result(
                status="enriched",
                method="greenhouse-api",
                error="",
                description=description,
                http_status=http_status,
                liveness_status="alive",
                liveness_span="",
                liveness_reason="",
                location=location,
            )
        return _make_fetch_result(
            status="not_available",
            method="greenhouse-api",
            error="descrição útil não encontrada",
            description="",
            http_status=http_status,
            liveness_status="unknown",
            liveness_span="",
            liveness_reason="",
            location=location,
        )
    except HTTPError as exc:
        try:
            return _http_error_result(exc, method="greenhouse-api", location="")
        finally:
            _safe_close(exc)
    except Exception as exc:
        return _make_fetch_result(
            status="error",
            method="greenhouse-api",
            error=f"{type(exc).__name__}: {_sanitize_error_text(exc)}",
            description="",
            http_status=None,
            liveness_status="unknown",
            liveness_span="",
            liveness_reason=type(exc).__name__,
            location="",
        )


def _extract_inhire_metadata(detail):
    if not isinstance(detail, dict):
        return None, None, None
    raw_wm = (
        detail.get("workplaceType")
        or detail.get("workModel")
        or detail.get("work_model")
        or detail.get("modality")
        or detail.get("type")
        or ""
    )
    work_model = _normalize_work_model_value(raw_wm) or None
    location = _clean_meta_text(detail.get("location") or detail.get("city")) or None
    location_complement = _clean_meta_text(detail.get("locationComplement"), max_len=300) or None
    return work_model, location, location_complement


def fetch_inhire_description(url, timeout=10, max_bytes=2500000):
    parsed = parse_inhire_url(url)
    if not parsed:
        return None
    tenant, job_id = parsed
    endpoint = f"{INHIRE_API}/{job_id}"
    last_result = None
    for attempt in range(2):
        req = Request(endpoint, headers={
            "X-Inhire-Client": "web-inhire", "X-Tenant": tenant,
            "Content-Type": "application/json", "Accept": "application/json",
            "User-Agent": "AgenteVagasEdson/2.2",
        })
        try:
            with safe_urlopen(req, timeout=timeout) as response:
                http_status = _response_status(response)
                payload = response.read(max_bytes + 1)[:max_bytes]
            detail = json.loads(payload.decode("utf-8-sig", errors="replace"))
            inhire_wm, inhire_loc, inhire_comp = _extract_inhire_metadata(detail)
            closed_span = _detect_closed_json_status(detail)
            if closed_span:
                return _make_fetch_result(
                    status="closed_soft_404",
                    method="inhire-api",
                    error=f"vaga encerrada ({closed_span})",
                    description="",
                    http_status=http_status,
                    liveness_status="dead_soft_404",
                    liveness_span=closed_span,
                    liveness_reason=f"inhire_status: {closed_span}",
                    location=inhire_loc,
                    work_model=inhire_wm,
                    location_complement=inhire_comp,
                )
            description = extract_inhire_description(detail)
            if description:
                return _make_fetch_result(
                    status="enriched",
                    method="inhire-api",
                    error="",
                    description=description,
                    http_status=http_status,
                    liveness_status="alive",
                    location=inhire_loc,
                    work_model=inhire_wm,
                    location_complement=inhire_comp,
                )
            return _make_fetch_result(
                status="not_available",
                method="inhire-api",
                error="descrição útil não encontrada",
                description="",
                http_status=http_status,
                liveness_status="unknown",
                location=inhire_loc,
                work_model=inhire_wm,
                location_complement=inhire_comp,
            )
        except HTTPError as exc:
            try:
                last_result = _http_error_result(exc, method="inhire-api")
            finally:
                _safe_close(exc)
            if last_result["liveness_status"] == "dead_http_404":
                return last_result
            if attempt == 0:
                continue
        except Exception as exc:
            last_result = _make_fetch_result(
                status="error",
                method="inhire-api",
                error=f"{type(exc).__name__}: {_sanitize_error_text(exc)}",
                description="",
                http_status=None,
                liveness_status="unknown",
                liveness_reason=type(exc).__name__,
            )
            if attempt == 0:
                continue
    return last_result or _make_fetch_result(status="error", method="inhire-api")


def fetch_generic_description(url, timeout=10, max_bytes=2500000):
    try:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"}:
            return _make_fetch_result(
                status="not_available",
                method="",
                error="URL não HTTP(S)",
                description="",
                http_status=None,
                liveness_status="unknown",
            )
        req = Request(url, headers={
            "User-Agent": "Mozilla/5.0 (compatible; AgenteVagasEdson/2.2)",
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.7",
        })
        with safe_urlopen(req, timeout=timeout) as response:
            http_status = _response_status(response)
            content_type = response.headers.get("Content-Type", "")
            charset = response.headers.get_content_charset() or "utf-8"
            payload = response.read(max_bytes + 1)[:max_bytes]
        try:
            body = payload.decode(charset, errors="replace")
        except LookupError:
            body = payload.decode("utf-8", errors="replace")
        is_soft_404, soft_span = detect_soft_404(body, url)
        if is_soft_404:
            return _make_fetch_result(
                status="closed_soft_404",
                method="",
                error=f"soft-404: {soft_span}"[:180],
                description="",
                http_status=http_status,
                liveness_status="dead_soft_404",
                liveness_span=soft_span,
                liveness_reason=f"soft_404: {soft_span}"[:180],
            )
        if "json" in content_type.lower():
            try:
                posting = walk_jobposting(json.loads(body))
                if posting:
                    description = posting_text(posting)
                    jp_wm, jp_loc = _extract_jobposting_metadata(posting)
                    if len(description) >= MIN_DESCRIPTION_CHARS:
                        return _make_fetch_result(
                            status="enriched",
                            method="json",
                            error="",
                            description=description[:30000],
                            http_status=http_status,
                            liveness_status="alive",
                            location=jp_loc or None,
                            work_model=jp_wm or None,
                        )
            except json.JSONDecodeError:
                pass
        description, method = extract_description_from_html(body)
        html_wm, html_loc = _extract_html_job_metadata(body)
        if description:
            return _make_fetch_result(
                status="enriched",
                method=method,
                error="",
                description=description,
                http_status=http_status,
                liveness_status="alive",
                location=html_loc or None,
                work_model=html_wm or None,
            )
        return _make_fetch_result(
            status="not_available",
            method="",
            error="descrição útil não encontrada",
            description="",
            http_status=http_status,
            liveness_status="unknown",
        )
    except HTTPError as exc:
        try:
            return _http_error_result(exc, method="")
        finally:
            _safe_close(exc)
    except Exception as exc:
        return _make_fetch_result(
            status="error",
            method="",
            error=f"{type(exc).__name__}: {_sanitize_error_text(exc)}",
            description="",
            http_status=None,
            liveness_status="unknown",
            liveness_reason=type(exc).__name__,
        )


def fetch_job_description(url, timeout=10, max_bytes=2500000):
    specific = fetch_inhire_description(url, timeout, max_bytes)
    if specific is None:
        specific = fetch_greenhouse_description(url, timeout, max_bytes)
    if specific and (
        specific.get("status") == "enriched"
        or specific.get("liveness_status") in DEAD_LIVENESS_STATUSES
    ):
        return specific
    generic = fetch_generic_description(url, timeout, max_bytes)
    if (
        generic.get("status") == "enriched"
        or generic.get("liveness_status") in DEAD_LIVENESS_STATUSES
    ):
        return generic
    if specific:
        if generic.get("error"):
            specific["error"] = f"{specific.get('error','')}; fallback: {generic['error']}".strip("; ")
        return specific
    return generic


def summarize_enrichment(jobs):
    attempted_jobs = [job for job in jobs if int(job.get("enrichment_attempts") or 0) > 0]
    enriched_jobs = [job for job in attempted_jobs if job.get("enrichment_status") == "enriched"]
    dead_404 = sum(1 for job in attempted_jobs if job.get("liveness_status") == "dead_http_404")
    dead_soft_404 = sum(1 for job in attempted_jobs if job.get("liveness_status") == "dead_soft_404")
    methods = {}
    for job in enriched_jobs:
        method = job.get("enrichment_method") or "unknown"
        methods[method] = methods.get(method, 0) + 1
    return {
        "attempted": len(attempted_jobs),
        "enriched": len(enriched_jobs),
        "failed": len(attempted_jobs) - len(enriched_jobs),
        "dead_404": dead_404,
        "dead_soft_404": dead_soft_404,
        "methods": methods,
    }


_GENERIC_CITY_PLACEHOLDERS = frozenset({"brasil", "brazil", "latam", "remoto", "remote", "anywhere", ""})


def _apply_enrichment_metadata(job, result):
    changed = False
    loc = str(result.get("location") or "").strip()
    raw_wm = str(result.get("work_model") or "").strip()
    norm_wm = _normalize_work_model_value(raw_wm) if raw_wm else ""
    comp = str(result.get("location_complement") or "").strip()

    if loc:
        if job.get("enrichment_location") != loc:
            job["enrichment_location"] = loc
        current_city = str(job.get("city") or "").strip()
        current_city_folded = current_city.lower()
        if not current_city or current_city_folded in _GENERIC_CITY_PLACEHOLDERS or norm_wm in {"hybrid", "onsite"}:
            if current_city != loc:
                job["city"] = loc
                changed = True

    if comp and job.get("location_complement") != comp:
        job["location_complement"] = comp
        changed = True

    if norm_wm and job.get("work_model") != norm_wm:
        job["work_model"] = norm_wm
        changed = True

    method_norm = str(result.get("method") or "").strip().lower()
    if norm_wm == "remote" and method_norm in {"inhire-api", "json-ld", "json", "gupy-api", "greenhouse-api"}:
        if not job.get("modality_confirmed_by_source"):
            job["modality_confirmed_by_source"] = True
            changed = True
    elif norm_wm in {"hybrid", "onsite"} and job.get("modality_confirmed_by_source"):
        job["modality_confirmed_by_source"] = False
        changed = True

    return changed


def needs_authoritative_modality_enrichment(job):
    """Indica vagas com URL de ATS estruturado (ex.: InHire) ou agregador sem modalidade verificada."""
    if not isinstance(job, dict):
        return False
    liveness = str(job.get("liveness_status") or "").strip().lower()
    if liveness in DEAD_LIVENESS_STATUSES:
        return False
    if int(job.get("enrichment_attempts") or 0) > 0:
        return False
    url = str(job.get("url") or "").strip()
    if not url:
        return False
    method = str(job.get("enrichment_method") or "").strip().lower()
    if parse_inhire_url(url) is not None and (method != "inhire-api" or liveness in {"unknown", "", "cached"}):
        return True
    source_norm = str(job.get("source") or "").strip().lower()
    if source_norm == "remotar" and liveness in {"unknown", "", "cached"}:
        wm_norm = _normalize_work_model_value(job.get("work_model") or "")
        city_folded = str(job.get("city") or "").strip().lower()
        if wm_norm != "remote" or city_folded not in _GENERIC_CITY_PLACEHOLDERS:
            return True
    return False


def enrich_jobs(
    jobs,
    score_fn,
    limit=40,
    workers=6,
    timeout=10,
    max_bytes=2500000,
    max_attempts=1,
    profile=None,
):
    candidates = [
        job for job in jobs[:limit]
        if (
            int(job.get("coverage") or 0) < 85
            or len(str(job.get("description") or "")) < 200
            or needs_authoritative_modality_enrichment(job)
        )
        and int(job.get("enrichment_attempts") or 0) < max_attempts
        and job.get("liveness_status") not in DEAD_LIVENESS_STATUSES
    ]
    if not candidates:
        return summarize_enrichment(jobs)

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(fetch_job_description, job["url"], timeout, max_bytes): job for job in candidates}
        for future in as_completed(futures):
            job = futures[future]
            job["enrichment_attempts"] = int(job.get("enrichment_attempts") or 0) + 1
            try:
                result = future.result()
            except Exception as exc:
                result = _make_fetch_result(
                    status="error",
                    method="",
                    error=f"{type(exc).__name__}: {_sanitize_error_text(exc)}",
                    description="",
                    http_status=None,
                    liveness_status="unknown",
                    liveness_reason=type(exc).__name__,
                )
            previous = str(job.get("description") or "")
            fetched = result.get("description") or ""
            liveness_status = result.get("liveness_status", "unknown")
            raw_status = result.get("status", "error")
            job["enrichment_method"] = result.get("method", "")
            job["enrichment_error"] = _sanitize_error_text(result.get("error", ""))
            job["http_status"] = result.get("http_status")
            job["liveness_status"] = liveness_status
            job["liveness_span"] = result.get("liveness_span", "")
            job["is_active"] = result.get("is_active")
            job["liveness_reason"] = result.get("liveness_reason", "")
            _apply_enrichment_metadata(job, result)

            if liveness_status not in DEAD_LIVENESS_STATUSES and len(fetched) >= MIN_DESCRIPTION_CHARS and len(fetched) > len(previous):
                job["description"] = fetched
                job["enrichment_status"] = "enriched"
            elif raw_status == "enriched":
                if liveness_status not in DEAD_LIVENESS_STATUSES and len(previous) >= MIN_DESCRIPTION_CHARS and len(fetched) >= MIN_DESCRIPTION_CHARS:
                    job["enrichment_status"] = "enriched"
                elif liveness_status in DEAD_LIVENESS_STATUSES:
                    job["enrichment_status"] = "closed_http_404" if liveness_status == "dead_http_404" else "closed_soft_404"
                else:
                    job["enrichment_status"] = "not_available"
            else:
                job["enrichment_status"] = raw_status

            job["description_length"] = len(str(job.get("description") or ""))
            if score_fn is not None:
                job["score"], job["reasons"] = score_fn(job, profile)
    return summarize_enrichment(jobs)


def verify_cached_finalists_liveness(
    jobs,
    score_fn=None,
    limit=20,
    workers=6,
    timeout=10,
    max_bytes=2500000,
    profile=None,
    include_unverified=False,
):
    """Verifica liveness HTTP e metadados ao vivo nos finalistas do cache local ou ainda não buscados no ATS."""
    safe_limit = max(0, int(limit or 0))
    targets = [
        job
        for job in (jobs or [])[:safe_limit]
        if isinstance(job, dict)
        and job.get("url")
        and (
            str(job.get("liveness_status") or "").strip().lower() == "cached"
            or (
                include_unverified
                and int(job.get("enrichment_attempts") or 0) == 0
                and str(job.get("liveness_status") or "unknown").strip().lower() in {"unknown", ""}
            )
        )
    ]
    stats = {
        "checked": 0,
        "alive": 0,
        "dead_404": 0,
        "dead_soft_404": 0,
        "unchanged_cached": 0,
    }
    if not targets:
        return stats

    safe_workers = max(1, int(workers or 1))
    with ThreadPoolExecutor(max_workers=safe_workers) as executor:
        futures = {
            executor.submit(fetch_job_description, job["url"], timeout, max_bytes): job
            for job in targets
        }
        for future in as_completed(futures):
            job = futures[future]
            stats["checked"] += 1
            if include_unverified and int(job.get("enrichment_attempts") or 0) == 0:
                job["enrichment_attempts"] = 1
            try:
                result = future.result()
            except Exception as exc:
                result = _make_fetch_result(
                    status="error",
                    method="",
                    error=f"{type(exc).__name__}: {_sanitize_error_text(exc)}",
                    description="",
                    http_status=None,
                    liveness_status="unknown",
                    liveness_reason=type(exc).__name__,
                )

            liveness_status = result.get("liveness_status", "unknown")
            http_status = result.get("http_status")

            if liveness_status in DEAD_LIVENESS_STATUSES:
                _apply_enrichment_metadata(job, result)
                job["liveness_status"] = liveness_status
                job["liveness_span"] = result.get("liveness_span", "")
                job["liveness_reason"] = result.get("liveness_reason", "")
                job["http_status"] = http_status
                job["is_active"] = False
                job["enrichment_status"] = (
                    "closed_http_404" if liveness_status == "dead_http_404" else "closed_soft_404"
                )
                job["enrichment_error"] = _sanitize_error_text(result.get("error", ""))
                job["enrichment_attempts"] = max(1, int(job.get("enrichment_attempts") or 0))
                if liveness_status == "dead_http_404":
                    stats["dead_404"] += 1
                else:
                    stats["dead_soft_404"] += 1
            elif liveness_status == "alive" or (
                http_status == 200 and liveness_status not in DEAD_LIVENESS_STATUSES
            ):
                job["liveness_status"] = "alive"
                job["http_status"] = http_status
                job["is_active"] = True
                job["enrichment_error"] = ""
                meta_changed = _apply_enrichment_metadata(job, result)
                previous = str(job.get("description") or "")
                fetched = str(result.get("description") or "")
                desc_grew = len(fetched) >= MIN_DESCRIPTION_CHARS and len(fetched) > len(previous)
                if desc_grew:
                    job["description"] = fetched
                    job["description_length"] = len(fetched)
                    job["enrichment_status"] = "enriched"
                    job["enrichment_method"] = result.get("method") or job.get("enrichment_method", "")
                elif meta_changed and result.get("method"):
                    job["enrichment_method"] = result.get("method") or job.get("enrichment_method", "")
                if job.get("enrichment_status") in {"", None, "not_attempted", "error", "not_available"}:
                    job["enrichment_status"] = "enriched"
                    if not job.get("enrichment_method") and result.get("method"):
                        job["enrichment_method"] = result.get("method")
                if (desc_grew or meta_changed) and score_fn is not None:
                    scored = score_fn(job, profile)
                    if isinstance(scored, tuple) and len(scored) == 2:
                        job["score"], job["reasons"] = scored
                stats["alive"] += 1
            else:
                if http_status is not None:
                    job["http_status"] = http_status
                liveness_reason = str(result.get("liveness_reason") or "").strip()
                if liveness_reason:
                    job["liveness_reason"] = liveness_reason
                if result.get("status") == "error" and result.get("error"):
                    job["enrichment_error"] = _sanitize_error_text(result.get("error", ""))
                if include_unverified and str(job.get("liveness_status") or "").strip().lower() != "cached":
                    job["enrichment_status"] = result.get("status") or "error"
                stats["unchanged_cached"] += 1

    return stats

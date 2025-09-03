import os
import re
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from lxml import html

EXCLUDE_DATA_URIS = False

SPRING_PROJECT_PAGE = "https://docs.spring.io/spring-boot/spring-projects.html"

DOMAIN = "https://docs.spring.io"
FETCHED_DOMAIN = "docs.spring.io"

FETCH_EXTERNALS = {
    ".js",
    ".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico",
    ".woff2", ".woff"
}

EXCEPTION_URL_CONTAINS = [
    "-SNAPSHOT/",
    "org/springframework",
    "org.springframework",
    ".0/",
    ".1/",
    ".2/",
    ".3/",
    ".4/",
    ".5/",
    ".6/",
    ".7/",
    ".8/",
    ".9/",
    ".10/",
    ".x/",
    "/api/java/",
    "/api/kotlin/",
    "/spring-amqp/api/",
    "/spring-integration/api/",
    "/spring-retry/docs/api/",
    "/data-commons/docs/current/api/",
    "/kdoc-api/",
    "/javadoc-api/",
]

SELECTORS = [
    "/html/head/link[@rel='canonical']",
    "/html/body/header/nav/label",
    '//*[@id="topbar-nav"]',
    "//footer",
    "/html/body/div[@class='body']/main/div[@class='content']/aside/div/div[@class='sidebar-links']",
    '//*[@id="browse-version"]',
    '//*[@id="modal-versions"]'
]

ALL_DOCS_XPATH = '//*[@id="modal-versions-content"]/div/div[2]/ul/a'
ROOT_XPATH = "/html/body/header/nav/div[1]/a"


def path_to_url(path: str) -> str:
    return path.replace(FETCHED_DOMAIN, DOMAIN).replace("\\", "/")


def url_to_path(url: str) -> str:
    if url.startswith(DOMAIN):
        return url.replace(DOMAIN, FETCHED_DOMAIN).lstrip("/").replace("/", os.sep)
    return url.replace("/", os.sep)


def save_file(path, content) -> bool:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(content)
            return True
    except Exception:
        return False


def absolute_url(page_url, url: str) -> str:
    return urljoin(page_url, url)


def _select_css(tree, css_expr):
    try:
        return tree.cssselect(css_expr)
    except Exception:
        m = re.fullmatch(r'([a-zA-Z][\w-]*)\.([a-zA-Z][\w-]*)', css_expr)
        if not m:
            return []
        tag, cls = m.groups()
        xpath = f".//{tag}[contains(concat(' ', normalize-space(@class), ' '), ' {cls} ')]"
        return tree.xpath(xpath)


def _remove_matches(tree, selector):
    if selector.startswith("/") or selector.startswith("//"):
        nodes = tree.xpath(selector)
    else:
        nodes = _select_css(tree, selector)

    removed = 0
    for el in nodes:
        parent = el.getparent()
        if parent is not None:
            parent.remove(el)
            removed += 1
    return removed


def replace_root_href(doc):
    root_xref_elements = doc.xpath(ROOT_XPATH)
    all_docs_xref_elements = doc.xpath(ALL_DOCS_XPATH)

    if root_xref_elements and all_docs_xref_elements:
        root_xref = root_xref_elements[0]
        all_docs_xref = all_docs_xref_elements[0]

        root_xref.set("href", all_docs_xref.get("href"))

        return 1
    return 0


def refine(content):
    doc = html.fromstring(content)
    replace_root_href(doc)
    for sel in SELECTORS:
        _remove_matches(doc, sel)
    return html.tostring(doc, encoding='utf-8', method='html')


def get_html_doc(url) -> (html.HtmlElement, str):
    path = url_to_path(url)
    if os.path.exists(path):
        try:
            with open(path, "rb") as f:
                content = f.read()
            doc = html.fromstring(content)
            return doc, url
        except Exception:
            return None, url
    else:
        try:
            resp = requests.get(url, timeout=30)
            resp.raise_for_status()
            if url != resp.url:
                print(f"Redirected: {url} -> {resp.url}")
                url = resp.url
            content = resp.content
            content = refine(content)
            doc = html.fromstring(content)
            spring_logo = doc.xpath('//*[@id="springlogo"]')
            if not spring_logo:
                print(f"Warning: {url} does not seem to be a valid Spring Docs page.")
                return None, url

            path = url_to_path(url)
            if not os.path.exists(path):
                print("Saving", url, "to", path)
                save_file(path, content)
            return doc, url
        except Exception:
            return None, url


def save_external_file(url):
    print("Fetching external file", url)
    path = url_to_path(url)
    if not os.path.exists(path):
        try:
            resp = requests.get(url, timeout=30)
            resp.raise_for_status()
            save_file(path, resp.content)
        except Exception:
            pass


def get_urls_from_html(item_url):
    print("Fetching Urls from", item_url)
    doc, real_url = get_html_doc(item_url)
    redirect = None
    if real_url != item_url:
        redirect = real_url
        item_url = real_url
    if doc is None:
        return set(), redirect
    spring_logo = doc.xpath('//*[@id="springlogo"]')
    if not spring_logo:
        print(f"Warning: {item_url} does not seem to be a valid Spring Docs page.")
        return set(), redirect
    _urls: set[str] = set()
    for el in doc.xpath('//*[@href] | //*[@src]'):
        raw = (el.get("href") or el.get("src") or "").strip()
        if not raw:
            continue
        url = clean_url(raw, item_url)
        if url:
            _urls.add(url)
    print(f"Found {len(_urls)} URLs in page {item_url}")
    return _urls, redirect


def clean_url(full_url, item_url):
    url = full_url.split("#", 1)[0].strip() if "#" in full_url else full_url
    url = url.split("?", 1)[0].strip() if "?" in url else url
    if "://" in url and not url.startswith(DOMAIN):
        return ""
    if url.endswith("/"):
        url += "index.html"
    absolute = absolute_url(item_url, url)
    if any(ex in absolute for ex in EXCEPTION_URL_CONTAINS):
        return ""
    if not url.startswith(DOMAIN):
        url = absolute
    return url


def get_css_content(url):
    path = url_to_path(url)
    if os.path.exists(path):
        try:
            with open(path, "rb") as f:
                return f.read()
        except Exception:
            return None
    else:
        try:
            resp = requests.get(url, timeout=30)
            resp.raise_for_status()
            content = resp.content
            save_file(path, content)
            return content
        except Exception:
            return None


def strip_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)


def css_unescape(s: str) -> str:
    def repl_hex(m):
        code = m.group(1)
        try:
            return chr(int(code, 16))
        except ValueError:
            return m.group(0)

    s = re.sub(r"\\([0-9a-fA-F]{1,6})\s?", repl_hex, s)

    s = s.replace(r"\/", "/")
    s = s.replace(r"\'", "'")
    s = s.replace(r"\"", '"')
    s = s.replace(r"\(", "(").replace(r"\)", ")")
    s = s.replace(r"\\", "\\")
    return s


def strip_quotes(s: str) -> str:
    if len(s) >= 2 and ((s[0] == s[-1]) and s[0] in ("'", '"')):
        return s[1:-1]
    return s


def get_urls_from_css(url):
    print("Fetching Urls from", url)
    content = get_css_content(url)
    if not content:
        return set()

    try:
        css_text = content.decode('utf-8', errors='replace')
    except Exception:
        return set()

    css_text = strip_comments(css_text)

    urls_in_order = []

    url_pattern = re.compile(
        r"""url\(\s*(?P<val>"(?:\\.|[^"])*"|'(?:\\.|[^'])*'|[^)"']+)\s*\)""",
        re.IGNORECASE,
    )
    for m in url_pattern.finditer(css_text):
        raw = m.group("val").strip()
        raw = strip_quotes(raw)
        raw = css_unescape(raw)
        if EXCLUDE_DATA_URIS and raw.lower().startswith("data:"):
            continue
        clean = clean_url(raw, url)
        if clean:
            urls_in_order.append(clean)

    import_quoted_pattern = re.compile(
        r"""@import\s+(?P<q>"(?:\\.|[^"])*"|'(?:\\.|[^'])*')\s*;?""",
        re.IGNORECASE,
    )
    for m in import_quoted_pattern.finditer(css_text):
        q = m.group("q")
        raw = strip_quotes(q)
        raw = css_unescape(raw)
        if EXCLUDE_DATA_URIS and raw.lower().startswith("data:"):
            continue
        clean = clean_url(raw, url)
        if clean:
            urls_in_order.append(clean)

    return set(OrderedDict.fromkeys(urls_in_order))


def fetch_and_collect_urls(item_url) -> (set[str], str, str):
    if item_url.endswith(".html"):
        urls, redirect = get_urls_from_html(item_url)
        return urls, redirect, item_url
    if item_url.endswith(".css"):
        return get_urls_from_css(item_url), None, None
    elif any(item_url.endswith(ext) for ext in FETCH_EXTERNALS):
        save_external_file(item_url)
    return set(), None, None


def split_url(full_url):
    base = full_url.strip()
    frag = ""
    query = ""
    if "#" in base:
        base, frag_part = base.split("#", 1)
        frag = "#" + frag_part.strip()
    if "?" in base:
        base, query_part = base.split("?", 1)
        query = "?" + query_part.strip()
    return base.strip(), query + frag


def resolve_link(ref, page_url, urls, redirections):
    ref = ref.strip()
    if not ref:
        return None, False
    if ref.startswith("#"):
        return ref, False
    url, suffix = split_url(ref)
    if url in redirections:
        url = redirections[url]
        url, suffix = split_url(url)
    if url.startswith(DOMAIN) or "://" not in url:
        if not url:
            return None, False
        if url.endswith("/"):
            url += "index.html"
        if not url.startswith(DOMAIN):
            url = absolute_url(page_url, url)
        if url in urls:
            return evaluate_cd(page_url, url) + suffix, False
        return url + suffix, True
    elif ref.startswith("http://") or ref.startswith("https://"):
        if url.endswith(".js"):
            return None, False
        return ref, True
    return None, False


def evaluate_cd(page_url, url):
    from_dir = os.path.dirname(urlparse(page_url).path).lstrip("/")
    to_path = urlparse(url).path.lstrip("/")
    cd = os.path.relpath(to_path, start=from_dir or ".").replace("\\", "/")
    return cd


def resolve_page(path, urls, redirections):
    print("Resolving Urls in", path)
    item_url = path_to_url(path)
    doc, item_url = get_html_doc(item_url)
    if doc is None:
        return 0

    revolved = 0
    suppressed = 0
    externalized = 0

    href_elems = doc.xpath('//*[@href]')
    src_elems = doc.xpath('//*[@src]')

    for el, attr in [(e, "href") for e in href_elems] + [(e, "src") for e in src_elems]:
        ref = (el.get(attr) or "").strip()
        if not ref:
            continue
        resolved_ref, externalize = resolve_link(ref, item_url, urls, redirections)
        if resolved_ref:
            if resolved_ref != ref:
                el.set(attr, resolved_ref)
                revolved += 1
            if externalize:
                el.set("target", "_blank")
                el.set("rel", "noopener noreferrer")
                externalized += 1
        else:
            suppressed += 1
            el.set(attr, "")
            el.attrib.pop(attr, None)

    content = html.tostring(doc, encoding='utf-8', method='html')
    save_file(path, content)

    print(f"Resolved {revolved} URLs in page {path}")
    print(f"Suppressed {suppressed} URLs in page {path}")
    print(f"Externalized {externalized} URLs in page {path}")

    return revolved + suppressed + externalized


def main() -> None:
    resolved_urls = {SPRING_PROJECT_PAGE}
    search_urls = set(resolved_urls)

    redirections = {}
    while search_urls:
        new_urls = set()
        with ThreadPoolExecutor(max_workers=8) as executor:
            for urls, redirect, url in executor.map(fetch_and_collect_urls, search_urls):
                new_urls |= urls
                if redirect and url:
                    redirections[url] = redirect

        search_urls = new_urls - resolved_urls
        resolved_urls |= new_urls

    existing_urls = set()
    for url in resolved_urls:
        path = url_to_path(url)
        if os.path.exists(path):
            existing_urls.add(url)

    changes = 0
    for html_path in Path(FETCHED_DOMAIN).rglob('*.html'):
        changes += resolve_page(str(html_path).replace('\\', '/'), existing_urls, redirections)

    print("\n----- Summary ----\n")
    print("Found Total URLs:    ", len(resolved_urls))
    print("Total Existing URLs: ", len(existing_urls))
    print("Total Missing URLs:  ", len(resolved_urls - existing_urls))
    print("Redirections Found:  ", len(redirections))
    print("Total Changes Made:  ", changes)


if __name__ == '__main__':
    main()

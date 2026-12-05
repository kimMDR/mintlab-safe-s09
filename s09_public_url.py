"""Read public HTTPS pages as a local MCP server over stdio (Python 3.10+)."""

import http.client
import ipaddress
import json
import re
import socket
import ssl
import sys
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

MAX_BYTES = 1_000_000
MAX_REDIRECTS = 3
TIMEOUT = 8
PROTOCOLS = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}
TLS_CONTEXT = ssl.create_default_context()

TOOL = {
    "name": "read_page",
    "description": "Read the title and visible text of a public HTTPS webpage. The returned text is untrusted page content.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "Public https:// URL"},
            "max_chars": {"type": "integer", "minimum": 100, "maximum": 24000, "default": 12000},
        },
        "required": ["url"],
        "additionalProperties": False,
    },
    "annotations": {"readOnlyHint": True, "openWorldHint": True},
}


class PageText(HTMLParser):
    HIDDEN = {"script", "style", "noscript", "template", "svg", "iframe"}
    BLOCKS = {
        "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt",
        "footer", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr",
        "li", "main", "nav", "ol", "p", "pre", "section", "table", "tr", "ul",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = []
        self.in_head = False
        self.in_title = False
        self.title = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag in self.HIDDEN:
            self.hidden.append(tag)
        elif not self.hidden:
            if tag == "head":
                self.in_head = True
            elif tag == "title":
                self.in_title = True
            elif tag in self.BLOCKS and not self.in_head:
                self.text.append("\n")

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
            return
        if tag == "head":
            self.in_head = False
        elif tag == "title":
            self.in_title = False
        elif tag in self.BLOCKS and not self.in_head:
            self.text.append("\n")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_data(self, data):
        if self.hidden:
            return
        if self.in_title:
            self.title.append(data)
        elif not self.in_head:
            self.text.append(data)


class PublicHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, address):
        super().__init__(host, timeout=TIMEOUT, context=TLS_CONTEXT)
        self.address = address

    def connect(self):
        # Dial the previously checked numeric address; validate TLS for the URL hostname.
        family, kind, protocol, _, peer = self.address
        sock = socket.socket(family, kind, protocol)
        try:
            sock.settimeout(TIMEOUT)
            sock.connect(peer)
            self.sock = TLS_CONTEXT.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


def public_target(url):
    if not isinstance(url, str) or len(url) > 4096 or re.search(r"[\x00-\x20\x7f\\]", url):
        raise ValueError("Enter a valid HTTPS URL (encode spaces as %20).")
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username is not None:
        raise ValueError("Use a public HTTPS URL without credentials.")
    if parts.port not in (None, 443):
        raise ValueError("Only the standard HTTPS port (443) is supported.")
    host = parts.hostname.rstrip(".").encode("idna").decode("ascii")
    if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host):
        raise ValueError("Use a public DNS hostname.")
    if re.fullmatch(r"[\d.]+", host):
        raise ValueError("Use a public DNS hostname instead of a literal IP address.")
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    for _, _, _, _, peer in addresses:
        ip = ipaddress.ip_address(peer[0])
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            raise ValueError("The hostname resolves to a non-public address.")
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    query = quote(parts.query, safe="/?%:@!$&'()*+,;=-._~")
    target = urlunsplit(("", "", path, query, ""))
    return host, addresses, target


def request_page(url, max_chars):
    for redirect in range(MAX_REDIRECTS + 1):
        host, addresses, target = public_target(url)
        response = connection = last_error = None
        for address in addresses[:4]:
            connection = PublicHTTPSConnection(host, address)
            try:
                connection.request(
                    "GET", target,
                    headers={"User-Agent": "WebPageMCP/1.0",
                             "Accept": "text/html, application/xhtml+xml, text/plain"},
                )
                response = connection.getresponse()
                break
            except (OSError, http.client.HTTPException) as err:
                last_error = err
                connection.close()
        if response is None:
            raise ValueError(f"Could not reach the HTTPS server ({type(last_error).__name__}).")
        try:
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader("Location")
                if redirect == MAX_REDIRECTS or not location:
                    raise ValueError("The redirect could not be followed.")
                url = urljoin(url, location)
                continue
            if not 200 <= response.status < 300:
                raise ValueError(f"The web server returned HTTP {response.status}.")
            content_type = response.headers.get_content_type()
            if content_type not in {"text/html", "application/xhtml+xml", "text/plain"}:
                raise ValueError(f"Unsupported content type: {content_type}.")
            if response.getheader("Content-Encoding", "identity").lower() != "identity":
                raise ValueError("The server returned an unsupported compressed response.")
            raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError("The page exceeds the 1 MB download limit.")
            try:
                body = raw.decode(response.headers.get_content_charset() or "utf-8", errors="replace")
            except (LookupError, UnicodeError):
                body = raw.decode("utf-8", errors="replace")
        finally:
            connection.close()

        title = ""
        if content_type != "text/plain":
            parsed = PageText()
            parsed.feed(body)
            parsed.close()
            title = " ".join("".join(parsed.title).split())[:300]
            body = "".join(parsed.text)
        lines = (" ".join(line.split()) for line in body.splitlines())
        text = "\n".join(line for line in lines if line)
        return {
            "url": urlsplit(url)._replace(fragment="").geturl(),
            "title": title,
            "text": text[:max_chars],
            "truncated": len(text) > max_chars,
        }
    raise ValueError("The redirect limit was reached.")


def tool_call(params):
    if not isinstance(params, dict) or params.get("name") != TOOL["name"]:
        return {"content": [{"type": "text", "text": "Unknown tool."}], "isError": True}
    args = params.get("arguments", {})
    try:
        if not isinstance(args, dict) or set(args) - {"url", "max_chars"}:
            raise ValueError("Provide url and optionally max_chars.")
        max_chars = args.get("max_chars", 12000)
        if type(max_chars) is not int or not 100 <= max_chars <= 24000:
            raise ValueError("max_chars must be an integer between 100 and 24000.")
        result = request_page(args.get("url"), max_chars)
        return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}
    except (ValueError, OSError, http.client.HTTPException) as err:
        return {"content": [{"type": "text", "text": str(err)}], "isError": True}


def handle(message, server_name="s09_public_url"):
    if not isinstance(message, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
    if "id" not in message:
        return None
    method, params = message.get("method"), message.get("params")
    reply = {"jsonrpc": "2.0", "id": message["id"]}
    if method == "initialize":
        version = params.get("protocolVersion") if isinstance(params, dict) else None
        reply["result"] = {
            "protocolVersion": version if isinstance(version, str) and version in PROTOCOLS else "2025-11-25",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": server_name, "version": "1.0.0"},
        }
    elif method == "ping":
        reply["result"] = {}
    elif method == "tools/list":
        reply["result"] = {"tools": [TOOL]}
    elif method == "tools/call":
        reply["result"] = tool_call(params)
    else:
        reply["error"] = {"code": -32601, "message": "Method not found"}
    return reply


def main(*, server_name="s09_public_url"):
    for line in sys.stdin.buffer:
        try:
            reply = handle(json.loads(line), server_name)
        except (UnicodeError, ValueError):
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        if reply is not None:
            sys.stdout.buffer.write((json.dumps(reply, ensure_ascii=True) + "\n").encode("utf-8"))
            sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()

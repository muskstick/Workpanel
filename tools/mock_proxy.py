# Stand-in for a proxy (a local proxy program, or a proxy provider's gateway), used only by
# tools\uitest.ps1 to check that an AI entry with a proxy of its own really sends its requests
# through that proxy. It forwards plain-HTTP requests (the mock model server speaks http) and
# writes one line per request to its log: "<METHOD> <full address>".
#
#   python mock_proxy.py <port> <log file> [user:password]
#
# With user:password it behaves like a provider's gateway: a request without exactly these
# credentials is answered with 407 and logged as "DENIED ...".
import base64, http.client, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

PORT = int(sys.argv[1])
LOG = sys.argv[2]
NEED = "Basic " + base64.b64encode(sys.argv[3].encode("utf-8")).decode("ascii") if len(sys.argv) > 3 else None
SKIP = ("proxy-connection", "connection", "proxy-authorization", "transfer-encoding", "content-length")


class Proxy(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def note(self, text):
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(text + "\n")

    def forward(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length) if length else None
        if NEED and self.headers.get("Proxy-Authorization") != NEED:
            self.note("DENIED %s %s" % (self.command, self.path))
            self.send_response(407)
            self.send_header("Proxy-Authenticate", 'Basic realm="mock proxy"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.note("%s %s" % (self.command, self.path))
        url = urlsplit(self.path)
        if url.scheme != "http" or not url.hostname:
            self.send_response(501)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        headers = {k: v for k, v in self.headers.items() if k.lower() not in SKIP}
        upstream = http.client.HTTPConnection(url.hostname, url.port or 80, timeout=60)
        upstream.request(self.command, url.path + ("?" + url.query if url.query else ""), body=body, headers=headers)
        answer = upstream.getresponse()
        data = answer.read()
        self.send_response(answer.status)
        for k, v in answer.getheaders():
            if k.lower() not in SKIP:
                self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
        self.close_connection = True

    do_GET = do_POST = forward


ThreadingHTTPServer(("127.0.0.1", PORT), Proxy).serve_forever()

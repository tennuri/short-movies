"""Pod'a dosya yüklemek için küçük PUT sunucusu: PUT /<token>/<ad> -> <hedef>/<ad>.
GET ile de aynı klasörden dosya verir (sonuçları indirmek için).

Kullanım: python yukleme_sunucu.py <token> <hedef_klasor> [port]
"""
import os
import sys
from http.server import HTTPServer, SimpleHTTPRequestHandler

TOKEN, HEDEF = sys.argv[1], os.path.abspath(sys.argv[2])
PORT = int(sys.argv[3]) if len(sys.argv) > 3 else 8000


class H(SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=HEDEF, **k)

    def _yol(self):
        parca = self.path.lstrip("/").split("/", 1)
        if len(parca) != 2 or parca[0] != TOKEN or ".." in parca[1]:
            return None
        return parca[1]

    def do_PUT(self):
        ad = self._yol()
        if not ad:
            self.send_error(403)
            return
        yol = os.path.join(HEDEF, ad)
        os.makedirs(os.path.dirname(yol), exist_ok=True)
        kalan = int(self.headers["Content-Length"])
        with open(yol, "wb") as f:
            while kalan:
                b = self.rfile.read(min(kalan, 1 << 20))
                if not b:
                    break
                f.write(b)
                kalan -= len(b)
        self.send_response(201)
        self.end_headers()
        self.wfile.write(b"ok\n")

    def do_GET(self):
        ad = self._yol()
        if ad is None:
            self.send_error(403)
            return
        self.path = "/" + ad
        super().do_GET()


HTTPServer(("0.0.0.0", PORT), H).serve_forever()

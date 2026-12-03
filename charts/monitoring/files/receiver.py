from http.server import BaseHTTPRequestHandler, HTTPServer
import json

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/health":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"OK")
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if self.path != "/alerts":
            self.send_response(404)
            self.end_headers()
            return

        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)

        try:
            payload = json.loads(body)

            print("Received Alertmanager notification:", flush=True)
            print(json.dumps(payload, indent=2), flush=True)

            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"received")

        except Exception as error:
            print(f"Error processing alert: {error}", flush=True)
            self.send_response(400)
            self.end_headers()

    def log_message(self, format, *args):
        print(format % args, flush=True)

print("Alert receiver listening on port 5001", flush=True)
HTTPServer(("0.0.0.0", 5001), Handler).serve_forever()

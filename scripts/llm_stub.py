import json
import os
import random
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# OBJECTS = [
#     "a water bottle",
#     "a coffee mug",
#     "a spoon",
#     "a fork",
#     "a book",
#     "a shoe",
#     "a toothbrush",
#     "a remote control",
#     "a cell phone",
#     "scissors",
#     "a banana",
#     "a backpack",
#     "a pillow",
#     "a towel",
#     "a pen",
#     "sunglasses",
#     "a hat",
#     "a bowl",
#     "keys",
#     "headphones",
# ]
OBJECTS = [
    "a cell phone"
]


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        body = json.dumps({"choices": [{"message": {"content": random.choice(OBJECTS)}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        return


if __name__ == "__main__":
    port = int(os.environ.get("LLM_STUB_PORT", "8765"))
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()

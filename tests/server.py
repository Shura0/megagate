from http.server import BaseHTTPRequestHandler, HTTPServer

class SimpleHTTPRequestHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        # Respond with a 200 OK
        self.send_response(200)
        self.send_header('Content-type', 'text/event-stream')
        self.end_headers()
        
        # Send a response string
        response_string = ":thump\n\n"
        self.wfile.write(response_string.encode('utf-8'))

def run(server_class=HTTPServer, handler_class=SimpleHTTPRequestHandler, port=8000):
    server_address = ('', port)
    httpd = server_class(server_address, handler_class)
    print(f'Serving on port {port}')
    httpd.serve_forever()

if __name__ == "__main__":
    run()
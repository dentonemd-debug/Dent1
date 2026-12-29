import os, sys
from http.server import BaseHTTPRequestHandler
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from sepcore.server import make_handler

_H = make_handler('assemble', None)


class handler(_H, BaseHTTPRequestHandler):
    pass

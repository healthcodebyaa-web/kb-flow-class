"""Vercel Python Function: reuse the same protected routes as the local server."""
from server import make_handler
from cloud_runtime import StoreProxy, AuthProxy

import ipaddress
import os

BaseHandler = make_handler(StoreProxy(), admin_auth=AuthProxy())


class handler(BaseHandler):
    def admin_post(self, path):
        # Vercel overwrites this header. Never trust it in the local server.
        if os.environ.get('VERCEL') == '1':
            address = self.headers.get('x-vercel-forwarded-for', '').split(',')[0].strip()
            try:
                address = str(ipaddress.ip_address(address))
            except ValueError:
                address = self.client_address[0]
            self.client_address = (address, self.client_address[1])
        return super().admin_post(path)

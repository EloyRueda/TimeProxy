import json
import time
import os
from mitmproxy import http

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE, "config.json")
USAGE_FILE = os.path.join(BASE, "usage.json")
HTML_403_FILE = os.path.join(BASE, "403.html")
GAP = 60          # segundos máximos entre peticiones para contar como "uso continuo"
FLUSH_EVERY = 30  # segundos entre escrituras a disco
KEEP_DAYS = 1     # días que se conservan (sólo 1)


def today():
    return time.strftime("%Y-%m-%d")

def get_client_ip(flow: http.HTTPFlow) -> str:
    peer = getattr(flow.client_conn, "peername", None)
    if peer and len(peer) >= 1 and peer[0]:
        ip = str(peer[0])
        if ip.startswith("::ffff:"):
            ip = ip[7:]
        return ip
    return "unknown"

class TimeLimiter:
    def __init__(self):
        self.config = {"default_time_limit_seconds": 86400, "domain_limits": {}}
        self.config_mtime = 0
        self.usage = {}
        self.last_seen = {}
        self.last_flush = 0
        self.dirty = False
        self.current_day = today()
        self.load_usage()

    # ---------- persistencia ----------
    def load_usage(self):
        try:
            with open(USAGE_FILE) as f:
                self.usage = json.load(f)
        except FileNotFoundError:
            self.usage = {}
        except Exception as e:
            print(f"[ERROR] usage.json ilegible: {e}", flush=True)
            self.usage = {}

        self.prune()

    def prune(self):
        cutoff = time.strftime(
            "%Y-%m-%d", time.localtime(time.time() - (KEEP_DAYS - 1) * 86400)
        )
        old = [d for d in self.usage if d < cutoff]
        for d in old:
            del self.usage[d]
        if old:
            self.dirty = True
            print(f"[INFO] Borrados días antiguos de usage.json: {old}", flush=True)

    def flush(self, force=False):
        now = time.time()
        if not self.dirty or (not force and now - self.last_flush < FLUSH_EVERY):
            return
        tmp = USAGE_FILE + ".tmp"
        try:
            with open(tmp, "w") as f:
                json.dump(self.usage, f, indent=4)
            os.replace(tmp, USAGE_FILE)
            self.dirty = False
            self.last_flush = now
        except Exception as e:
            print(f"[ERROR] No se pudo guardar usage.json: {e}", flush=True)

    def reload_config(self):
        try:
            m = os.path.getmtime(CONFIG_FILE)
            if m != self.config_mtime:
                with open(CONFIG_FILE) as f:
                    self.config = json.load(f)
                self.config_mtime = m
                print("[INFO] config.json recargado", flush=True)
        except Exception as e:
            print(f"[ERROR] config.json: {e}", flush=True)

    # ---------- lógica ----------
    def match_domain(self, host):
        host = host.lower()
        if host.startswith("www."):
            host = host[4:]
        for domain in self.config.get("domain_limits", {}):
            d = domain.lower().replace("www.", "")
            if host == d or host.endswith("." + d):
                return domain
        return None

    def request(self, flow: http.HTTPFlow):
        if flow.request.method == "CONNECT":
            return

        day_str = today()
        if day_str != self.current_day:
            self.flush(force=True)
            self.current_day = day_str
            self.prune()
            self.last_seen.clear()

        self.reload_config()

        host = flow.request.pretty_host or flow.request.host or ""
        matched = self.match_domain(host)
        domain_limits = self.config.get("domain_limits", {})
        default_limit = self.config.get("default_time_limit_seconds", 86400)

        if matched is not None:
            key = matched
            limit = domain_limits.get(matched, default_limit)
        else:
            key = "global"
            limit = default_limit

        client_ip = get_client_ip(flow)
        day = self.usage.setdefault(day_str, {})
        client_usage = day.setdefault(client_ip, {})
        used = client_usage.get(key, 0)

        if limit == 0 or (limit > 0 and used >= limit):
            try:
                with open(HTML_403_FILE, encoding="utf-8") as f:
                    body = f.read()
            except Exception:
                body = "<h1>ERROR 403: Límite de tiempo alcanzado para este sitio</h1>"
            flow.response = http.Response.make(
                403, body, {"Content-Type": "text/html; charset=utf-8"}
            )
            return

        now = time.time()
        seen_key = (client_ip, key)
        last = self.last_seen.get(seen_key)
        if last is not None and 0 < now - last <= GAP:
            client_usage[key] = used + (now - last)
            self.dirty = True
        self.last_seen[seen_key] = now
        self.flush()

    def done(self):
        self.flush(force=True)


addons = [TimeLimiter()]

import base64
from http.server import ThreadingHTTPServer
import threading
import urllib.error
import urllib.request
import unittest

from influx_dashboard.server import DashboardConfig, DashboardHandler, build_flux_query, parse_influx_csv, request_options


class DashboardServerTests(unittest.TestCase):
    def config(self, auth_user="", auth_password=""):
        return DashboardConfig(
            influx_url="https://influx.example.com",
            influx_token="token",
            influx_org="org",
            influx_bucket="machine_data",
            influx_measurement="plc_events",
            default_window="-15m",
            default_fields=["go", "ls", "run", "alm"],
            query_limit=500,
            poll_seconds=2,
            auth_user=auth_user,
            auth_password=auth_password,
        )

    def test_parse_pivoted_influx_csv(self):
        csv_text = """#datatype,string,long,dateTime:RFC3339,dateTime:RFC3339,dateTime:RFC3339,string,string,string,string,long,long,long
#group,false,false,true,true,false,true,true,true,true,false,false,false
#default,_result,,,,,,,,,,
,result,table,_start,_stop,_time,_measurement,plant_id,hub_id,node_id,go,ls,run
,,0,2026-05-03T10:00:00Z,2026-05-03T10:15:00Z,2026-05-03T10:12:05Z,plc_events,demo,hub-1,1,1185,38,1
"""
        records = parse_influx_csv(csv_text)

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["tags"]["node_id"], "1")
        self.assertEqual(records[0]["fields"]["go"], 1185)
        self.assertEqual(records[0]["fields"]["run"], 1)
        self.assertIsInstance(records[0]["timestamp_ms"], int)

    def test_build_flux_query_escapes_values_and_filters(self):
        config = self.config()
        options = request_options(
            config,
            "window=-5m&fields=go,ls,unsafe-name&hub_id=hub-raspberry-1&node_id=1",
        )
        query = build_flux_query(config, options)

        self.assertIn('from(bucket: "machine_data")', query)
        self.assertIn('r._measurement == "plc_events"', query)
        self.assertIn('set: ["go", "ls"]', query)
        self.assertIn('r.hub_id == "hub-raspberry-1"', query)
        self.assertIn('r.node_id == "1"', query)
        self.assertIn("limit(n: 500)", query)

    def test_healthz_is_public_when_auth_is_enabled(self):
        server, base_url = self.start_server(self.config(auth_user="admin", auth_password="secret"))
        try:
            with urllib.request.urlopen(f"{base_url}/healthz", timeout=3) as response:
                self.assertEqual(response.status, 200)
        finally:
            self.stop_server(server)

    def test_root_requires_basic_auth_when_enabled(self):
        server, base_url = self.start_server(self.config(auth_user="admin", auth_password="secret"))
        try:
            with self.assertRaises(urllib.error.HTTPError) as raised:
                urllib.request.urlopen(f"{base_url}/", timeout=3)
            self.assertEqual(raised.exception.code, 401)
            raised.exception.close()

            token = base64.b64encode(b"admin:secret").decode("ascii")
            request = urllib.request.Request(
                f"{base_url}/api/config",
                headers={"Authorization": f"Basic {token}"},
            )
            with urllib.request.urlopen(request, timeout=3) as response:
                self.assertEqual(response.status, 200)
        finally:
            self.stop_server(server)

    def start_server(self, config):
        server = ThreadingHTTPServer(("127.0.0.1", 0), DashboardHandler)
        server.config = config
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        server._test_thread = thread
        host, port = server.server_address
        return server, f"http://{host}:{port}"

    def stop_server(self, server):
        server.shutdown()
        server.server_close()
        server._test_thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()

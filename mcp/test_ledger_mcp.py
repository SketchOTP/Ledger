import json
import unittest

import httpx
from ledger_mcp import create_app
from starlette.testclient import TestClient

ALICE = "A" * 43
BOB = "B" * 43
DEV = "D" * 43
REVOKED = "R" * 43
SOURCE_ID = "3392fc64-c94d-4938-9cfc-9cd3cc1b932a"
BILL_ID = "c98c38d1-82ec-47de-93a8-5158d9d80c71"
HEADERS = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.upstream_requests = []
        self.response_token = False
        self.bad_upstream = False
        self.authenticated_writes = []
        self.received_deposits = set()

        def upstream(request):
            self.upstream_requests.append(request)
            token = request.headers["Authorization"].removeprefix("Bearer ")
            owner = {ALICE: "alice", BOB: "bob", DEV: "dev-local"}.get(token)
            if not owner:
                return httpx.Response(401)
            if request.url.path == "/api/auth/me":
                return httpx.Response(200, json={"id": owner})
            if self.bad_upstream:
                return httpx.Response(500, text=token)
            if request.method != "GET":
                payload = json.loads(request.content)
                self.authenticated_writes.append((owner, request.method, request.url.path, payload))
                if request.url.path in {
                    f"/api/income/sources/{SOURCE_ID}", "/api/income/mark-received",
                    f"/api/bills/{BILL_ID}/mark-paid",
                } and owner != "alice":
                    return httpx.Response(404)
                if request.url.path == "/api/income/mark-received":
                    deposit = payload["income_source_id"], payload["pay_date"]
                    if deposit in self.received_deposits:
                        return httpx.Response(409)
                    self.received_deposits.add(deposit)
                return httpx.Response(200, json={"record": payload})
            if request.url.path == "/api/income/sources":
                if self.response_token:
                    sources = [{"source_name": token}]
                elif owner == "alice":
                    sources = [{"id": SOURCE_ID, "owner": "primary", "notes": "retain", "source_name": owner}]
                else:
                    sources = [{"source_name": owner}]
                return httpx.Response(200, json=sources)
            if request.url.path == "/api/cashflow/plan":
                return httpx.Response(200, json={"owner": owner, "days": request.url.params["days"]})
            return httpx.Response(404)

        self.transport = httpx.MockTransport(upstream)
        self.client = self.connect()

    def connect(self, **settings):
        client = TestClient(
            create_app(upstream_transport=self.transport, **settings),
            base_url="http://127.0.0.1:19543",
        )
        return self.enterContext(client)

    def message(self, method, params=None, token=ALICE, headers=None):
        auth = {"Authorization": f"Bearer {token}"} if token else {}
        return self.client.post(
            "/mcp",
            headers={**HEADERS, **auth, **(headers or {})},
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        )

    def read_tool(self, name, token=ALICE, arguments=None):
        return self.message("tools/call", {"name": name, "arguments": arguments or {}}, token)

    def test_missing_revoked_and_dev_sessions_denied(self):
        for token in (None, REVOKED, DEV):
            with self.subTest(token=token):
                response = self.message("tools/list", token=token)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.headers["WWW-Authenticate"], "Bearer")
        self.assertEqual([r.url.path for r in self.upstream_requests], ["/api/auth/me", "/api/auth/me"])

    def test_initialization_and_strict_transport(self):
        response = self.message("initialize", {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "ledger-bridge-test", "version": "1"},
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["result"]["serverInfo"]["name"], "Ledger")
        self.assertGreaterEqual(
            self.message("tools/list", headers={"Host": "other.invalid"}).status_code, 400,
        )
        self.assertGreaterEqual(
            self.message("tools/list", headers={"Origin": "https://other.invalid"}).status_code, 400,
        )

    def test_each_session_reads_its_own_forecast_and_deposits(self):
        for token, owner in ((ALICE, "alice"), (BOB, "bob")):
            deposits = self.read_tool("list_scheduled_deposits", token).json()["result"]["structuredContent"]
            self.assertEqual([source["source_name"] for source in deposits["deposits"]], [owner])
            forecast = self.read_tool("get_cashflow_plan", token, {"days": 60}).json()["result"]["structuredContent"]
            self.assertEqual(forecast["plan"], {"owner": owner, "days": "60"})
        self.assertTrue(all(r.url.host == "127.0.0.1" and r.method == "GET" for r in self.upstream_requests))

    def test_only_static_read_tools_and_valid_horizons(self):
        tools = self.message("tools/list").json()["result"]["tools"]
        self.assertEqual({tool["name"] for tool in tools}, {"list_scheduled_deposits", "get_cashflow_plan"})
        self.assertTrue(all(tool["annotations"]["readOnlyHint"] for tool in tools))
        self.assertTrue(self.read_tool("delete_bill").json()["result"]["isError"])
        self.assertTrue(self.read_tool("get_cashflow_plan", arguments={"days": 5}).json()["result"]["isError"])
        self.assertEqual({r.url.path for r in self.upstream_requests}, {"/api/auth/me"})

    def test_opt_in_writes_have_bounded_edit_and_receipt_operations(self):
        self.client = self.connect(allow_writes=True)
        tools = self.message("tools/list").json()["result"]["tools"]
        self.assertEqual(
            {tool["name"] for tool in tools if tool["annotations"]["readOnlyHint"] is False},
            {"create_deposit", "update_deposit", "mark_deposit_received", "create_bill", "mark_bill_paid"},
        )
        deposit = {"name": "Refund", "amount": 35.25, "frequency": "once", "deposit_date": "2030-01-03"}
        bill = {"name": "Phone", "amount": 20, "recurrence": "monthly", "due_date": "2030-01-02"}
        tool_calls = (
            ("create_deposit", deposit),
            ("update_deposit", {**deposit, "source_id": SOURCE_ID}),
            ("create_bill", bill),
            ("mark_bill_paid", {"bill_id": BILL_ID, "due_date": bill["due_date"]}),
            ("mark_deposit_received", {"source_id": SOURCE_ID, "scheduled_date": deposit["deposit_date"]}),
        )
        for name, arguments in tool_calls:
            with self.subTest(name=name):
                response = self.read_tool(name, arguments=arguments).json()["result"]
                self.assertFalse(response.get("isError"), response)
        self.assertEqual(self.authenticated_writes[1][3]["notes"], "retain")
        name, arguments = tool_calls[-1]
        duplicate = self.read_tool(name, arguments=arguments).json()["result"]
        self.assertTrue(duplicate["isError"])
        self.assertEqual(len(self.received_deposits), 1)

    def test_opt_in_rejects_wrong_account_and_bad_parameters(self):
        self.client = self.connect(allow_writes=True)
        edit = {"source_id": SOURCE_ID, "name": "Refund", "amount": 35, "frequency": "once",
                "deposit_date": "2030-01-03"}
        wrong_account = self.read_tool("update_deposit", BOB, edit).json()["result"]
        self.assertTrue(wrong_account["isError"])
        wrong_bill = self.read_tool("mark_bill_paid", BOB, {"bill_id": BILL_ID, "due_date": "2030-01-03"})
        self.assertTrue(wrong_bill.json()["result"]["isError"])
        self.assertEqual(self.read_tool("update_deposit", REVOKED, edit).status_code, 401)
        count = len(self.authenticated_writes)
        for change in ({"source_id": "../bills"}, {"amount": 0}, {"frequency": "bogus"}, {"deposit_date": "bad"}):
            with self.subTest(change=change):
                result = self.read_tool("update_deposit", arguments={**edit, **change}).json()["result"]
                self.assertTrue(result["isError"])
        self.assertEqual(len(self.authenticated_writes), count)

    def test_no_credentials_in_upstream_data_or_errors(self):
        self.response_token = True
        self.assertNotIn(ALICE, self.read_tool("list_scheduled_deposits").text)
        self.bad_upstream = True
        response = self.read_tool("list_scheduled_deposits")
        self.assertTrue(response.json()["result"]["isError"])
        self.assertNotIn(ALICE, response.text)


if __name__ == "__main__":
    unittest.main()

"""gateway/files/.../fidelity_read.py: a balance with no date from the provider is never said to be fresh. Made-up data, no amounts."""

import importlib.util
import pathlib
import sys
import types
import unittest
from unittest import mock

PATH = pathlib.Path(__file__).parents[1] / "gateway/files/lifeos/platform/fidelity_read.py"
NOW = "2027-03-10T12:00:00+00:00"


def reader_module():
    money = types.SimpleNamespace(MISSING="missing")
    names = {"lifeos": mock.MagicMock(), "lifeos.platform": mock.MagicMock(), "lifeos.platform.money_summary": money}
    spec = importlib.util.spec_from_file_location("made_up_fidelity", PATH)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {**names, spec.name: module}):
        spec.loader.exec_module(module)
    return module


def read(*dates):
    """A read of one made-up cash account per date."""
    f = reader_module()
    ids = [f"made-up-{n}" for n in range(len(dates))]
    accounts = [{"account_id": i, "type": "depository", "balances": {"last_updated_datetime": d}} for i, d in zip(ids, dates)]
    more = {"/accounts/balance/get": {"accounts": accounts}, "/investments/holdings/get": {"accounts": accounts},
            "/investments/transactions/get": {"investment_transactions": [], "total_investment_transactions": 0}}  # fmt: skip
    item = {"item": {"item_id": "made-up", "institution_id": f.FIDELITY}}
    reader = f.FidelityReader(lambda path, body: f.Answer({**item, **more[path]}, NOW), lambda name: "made-up", enabled=True)
    return reader.read([f.AccountConsent(i, True) for i in ids], now=NOW)


class Balances(unittest.TestCase):
    def test_a_balance_with_no_date_says_stale_unknown(self):
        for date in (None, "no date", "2027-03-11T12:00:00+00:00"):  # none, unreadable, in the future
            got = read(date)
            self.assertEqual((got["balances"][0]["as_of"], got["balances"][0]["stale"]), ("missing", "unknown"), date)
            self.assertEqual(got["status"], "partial")
            self.assertIn("balances_date_unknown", got["partial"])
            self.assertNotIn("balances_stale", got["partial"])
            self.assertIn("several days old", got["note"])

    def test_a_dated_balance_is_judged_by_its_date(self):
        fresh, old = read(NOW), read("2027-03-04T12:00:00+00:00")
        self.assertEqual((fresh["status"], fresh["balances"][0]["stale"], "note" in fresh), ("ok", False, False))
        self.assertEqual((old["balances"][0]["stale"], old["partial"], "note" in old), (True, ["balances_stale"], False))


if __name__ == "__main__":
    unittest.main()

import unittest
from unittest.mock import MagicMock, patch

from advisor import store


class WorkspaceWriteTests(unittest.TestCase):
    def test_commit_before_close_with_and_without_trade(self):
        buy = dict(symbol="TEST", side="buy", shares=1, price=10, total=10,
                   cash_before=20, cash_after=10, realized=None)
        for trade in (buy, None):
            with self.subTest(trade=trade), patch.object(store, "connection") as connect, store.for_user(7):
                conn = connect.return_value
                cursor = conn.execute.return_value
                cursor.rowcount = 1
                cursor.execute.return_value = []
                store.write(store._to_state({name: {} for name, _, _ in store.TABLES}), 3, trade=trade)
                events = [call[0] for call in conn.mock_calls]
                self.assertEqual(events[-2:], ["commit", "close"])
                conn.commit.assert_called_once_with()
                inserts = [call for call in cursor.execute.call_args_list
                           if "INSERT dbo.UserPortfolioTransaction" in call.args[0]]
                self.assertEqual(len(inserts), int(trade is not None))
                if trade:
                    self.assertEqual(inserts[0].args[1:3], (7, 4))

from unittest import TestCase
from pathlib import Path

from backend.app import accounts, audit
from backend.app.services import role_policy
from backend.app.storage.local_case_store import ApiError, Store
from backend.tests.tempdir import temporary_directory


class RolePolicyTest(TestCase):
    def test_defaults_seed_idempotently_and_resolve_by_state_and_type(self):
        with temporary_directory() as directory:
            store = Store(Path(directory))
            Store(Path(directory))
            self.assertEqual(role_policy.current(store)["version"], 1)
            california = role_policy.resolve(store, "California (US)", "Limited Liability Company")
            self.assertIn("member", california["responsible_roles"])
            self.assertIn("member", role_policy.fallback_policy(
                "California", "Unmapped entity")["responsible_roles"])
            delaware = role_policy.resolve(store, "Delaware (US)", "Limited Liability Company")
            self.assertIn("member", delaware["review_roles"])
            corporation = role_policy.resolve(store, "Delaware (US)", "Corporation")
            self.assertIn("manager", corporation["review_roles"])
            unknown = role_policy.resolve(store, "Unknown State", "Unmapped entity")
            self.assertEqual(unknown["state_key"], "Unknown State")
            self.assertEqual(unknown["company_type_key"], "Other")
            self.assertIn("director", unknown["responsible_roles"])

    def test_publish_creates_immutable_version_and_audit(self):
        with temporary_directory() as directory:
            store = Store(Path(directory))
            actor_id = accounts.add_account(store, "policy-boss", "Policy-pass-123", "superadmin")
            with store.db() as db:
                actor = dict(db.execute("SELECT * FROM accounts WHERE id=?", (actor_id,)).fetchone())
            current = role_policy.current(store)
            entries = []
            for item in current["entries"]:
                row = {key: value for key, value in item.items() if key != "id"}
                row["active"] = True
                entries.append(row)
            entries.append({
                "state": "Delaware", "company_type": "LLP",
                "responsible_roles": ["partner", "managing_partner"],
                "review_roles": ["member"], "ignored_roles": [],
                "inactive_action": "supplement", "terminal_action": "block", "active": True,
            })
            published = role_policy.publish(store, actor, entries, "127.0.0.1")
            self.assertEqual(published["version"], 2)
            self.assertEqual(role_policy.version(store, current["id"])["version"], 1)
            resolved = role_policy.resolve(store, "Delaware", "LLP")
            self.assertEqual(resolved["version"], 2)
            self.assertEqual(resolved["inactive_action"], "supplement")
            with store.db() as db:
                logs = audit.list_logs(store, actor, {"action": "role_policy.publish"})
            self.assertEqual(logs["total"], 1)
            self.assertEqual(logs["items"][0]["after"]["version"], 2)

    def test_publish_rejects_overlapping_roles_and_missing_global_default(self):
        with temporary_directory() as directory:
            store = Store(Path(directory))
            actor_id = accounts.add_account(store, "policy-boss", "Policy-pass-123", "superadmin")
            with store.db() as db:
                actor = dict(db.execute("SELECT * FROM accounts WHERE id=?", (actor_id,)).fetchone())
            with self.assertRaises(ApiError):
                role_policy.publish(store, actor, [{
                    "state": "*", "company_type": "*", "responsible_roles": ["member"],
                    "review_roles": ["member"], "ignored_roles": [], "active": True,
                }])
            with self.assertRaises(ApiError):
                role_policy.publish(store, actor, [{
                    "state": "California", "company_type": "LLC",
                    "responsible_roles": ["member"], "review_roles": [], "ignored_roles": [],
                    "active": True,
                }])

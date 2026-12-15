"""SPEC 2 part 14 T73: the compose file for our own server; no Mini App -> the menu button goes back — no network."""

import os
import unittest
from pathlib import Path
from unittest import mock

import yaml

COMPOSE = Path(__file__).resolve().parents[1] / "docker-compose.hetzner.yml"


class ComposeTest(unittest.TestCase):
    def setUp(self):
        self.text = COMPOSE.read_text()
        self.compose = yaml.safe_load(self.text)

    def test_no_coolify_values_ports_only_on_localhost_every_service_restarts(self):
        self.assertNotIn("SERVICE_", self.text)
        services = self.compose["services"]
        self.assertEqual(set(services), {"postgres", "worker", "bot"})
        for name, service in services.items():
            for port in service.get("ports", []):  # T80: only the overview page, only on this machine
                self.assertTrue(port.startswith("127.0.0.1:"), (name, port))
            self.assertEqual(service.get("restart"), "unless-stopped", name)
        self.assertEqual(services["bot"]["ports"], ["127.0.0.1:8471:8080"])
        self.assertNotIn("MINI_APP_URL", self.text)

    def test_the_bot_has_what_the_code_reads(self):
        env = "\n".join(self.compose["services"]["bot"]["environment"])
        for name in ("BLOCK=bot", "DATABASE_URL=", "TELEGRAM_TOKEN="):
            self.assertIn(name, env)
        env = "\n".join(self.compose["services"]["worker"]["environment"])
        for name in ("BLOCK=worker", "DATABASE_URL=", "OPENROUTER_API_KEY="):
            self.assertIn(name, env)


class MenuButtonTest(unittest.TestCase):
    def run_setup(self, url):
        from bot import main as bot

        conn = mock.MagicMock()
        conn.execute.return_value.fetchone.return_value = (1,)  # a subscriber exists
        env = {"MINI_APP_URL": url} if url else {}
        with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(bot, "api") as api:
            if not url:
                for name in ("MINI_APP_URL", "RAILWAY_PUBLIC_DOMAIN", "COOLIFY_URL"):
                    os.environ.pop(name, None)
            bot.setup(conn)
        return [c.args[1]["menu_button"] for c in api.call_args_list if c.args[0] == "setChatMenuButton"]

    def test_without_an_address_the_menu_button_goes_back_to_default(self):
        self.assertEqual(self.run_setup(None), [{"type": "default"}])

    def test_with_an_address_the_mini_app_button_stays(self):
        buttons = self.run_setup("https://feed.example")
        self.assertEqual(buttons[0]["type"], "web_app")


if __name__ == "__main__":
    unittest.main()

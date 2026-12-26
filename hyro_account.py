#!/usr/bin/env python3
"""
Adds HyroTrader accounts to a running Hummingbot API, each with its own limits. Needs nothing but Python.

    python3 hyro_account.py add hyro_2500    add an account, or replace its key and limits
    python3 hyro_account.py list             show the limits of all accounts

Condor's Settings -> Keys page does the same for the account "master_account" only.
"""
import argparse
import base64
import getpass
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONNECTOR = "hyro_perpetual"
LIMITS = ("starting_balance", "daily_loss_pct", "total_loss_pct", "trade_loss_pct", "guard_pct", "stop_loss_pct",
          "daily_profit_stop_pct", "max_position_value", "coins")


def request(path, body=None):
    env = dict(line.split("=", 1) for line in (ROOT / ".env").read_text().splitlines()
               if "=" in line and not line.startswith("#"))
    login = base64.b64encode(f"{env['USERNAME']}:{env['PASSWORD']}".encode()).decode()
    call = urllib.request.Request(
        os.environ.get("HUMMINGBOT_API_URL", "http://localhost:8000") + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Basic {login}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(call, timeout=60) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        sys.exit(f"The API refused this: {error.read().decode(errors='replace')}")
    except urllib.error.URLError as error:
        sys.exit(f"The API is not running ({error.reason}). Start it with: make deploy")


def saved_limits():
    """The limits are saved as plain text next to the encrypted keys."""
    accounts = {}
    for file in sorted((ROOT / "bots" / "credentials").glob(f"*/connectors/{CONNECTOR}.yml")):
        found = re.findall(rf"^({'|'.join(LIMITS)}): *(.*?) *$", file.read_text(), re.MULTILINE)
        accounts[file.parts[-3]] = {name: value.strip("'\"") for name, value in found}
    return accounts


def coin_set(coins):
    return {coin.strip().upper() for coin in coins.split(",") if coin.strip()}


def clashes(account, coins):
    """Accounts that may trade one of these coins too."""
    mine = coin_set(coins)
    return [other for other, limits in saved_limits().items() if other != account and (
        mine & coin_set(limits.get("coins", "")) or "ALL" in mine | coin_set(limits.get("coins", "")))]


def add(account):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", account):
        sys.exit("Use only letters, numbers, _ and - in the account name")
    credentials = {}
    print("Press Enter to accept a default.\n")
    for name, field in request(f"/connectors/{CONNECTOR}/config-map").items():
        text = f"{field.get('prompt') or name}: "
        # Keys are not shown while typing.
        value = (getpass.getpass(text) if field["type"] == "SecretStr" else input(text)).strip()
        if value:
            credentials[name] = value
        elif field["required"] or name == "starting_balance":
            sys.exit(f"{name} is required. Nothing was saved")

    # An empty answer stands for the default.
    others = clashes(account, credentials.get("coins", "BTC,ETH"))
    if others:
        sys.exit(f"Nothing was saved: {', '.join(others)} may trade the same coins. HyroTrader forbids the same or "
                 "opposite trades on two accounts, so give each account different coins")

    if account not in request("/accounts/"):
        request(f"/accounts/add-account?account_name={account}", {})
    request(f"/accounts/add-credential/{account}/{CONNECTOR}", credentials)
    print(f"\nSaved. Choose the account {account} when you deploy a bot or create an agent.")


def show():
    accounts = saved_limits()
    if not accounts:
        print("No Hyro accounts yet. Add one with: python3 hyro_account.py add <name>")
    for account, limits in accounts.items():
        print(account)
        for name in LIMITS:
            print(f"  {name:<22} {limits.get(name, 'not set')}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("add").add_argument("account")
    commands.add_parser("list")
    arguments = parser.parse_args()
    if arguments.command == "add":
        add(arguments.account)
    else:
        show()

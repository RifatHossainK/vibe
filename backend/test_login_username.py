"""Login with email OR username (2026-11-18).

POST /api/auth/login accepts one `identifier`:
- contains "@" -> look up by email (case-insensitive)
- otherwise -> look up by username (case-insensitive; stored lowercase)
Wrong identifier or wrong password -> 401 "Incorrect email or password".
"""
import asyncio
import sys

import httpx

BASE = "http://127.0.0.1:8000"
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


async def main():
    async with httpx.AsyncClient(base_url=BASE, timeout=30, trust_env=False) as c:
        # ---- register still works unchanged, explicit username ----
        r = await c.post("/api/auth/register", json={
            "display_name": "Alice", "email": "alice@example.com",
            "password": "secret123", "username": "alice_w"})
        check("register with username 201", r.status_code == 201,
              str(r.status_code) + " " + r.text[:200])
        a = r.json() if r.status_code == 201 else {}
        check("registered username stored", a.get("username") == "alice_w",
              str(a.get("username")))

        # ---- login with email (the old way) ----
        r = await c.post("/api/auth/login", json={
            "identifier": "alice@example.com", "password": "secret123"})
        check("login with email 200", r.status_code == 200
              and "access_token" in r.json(), str(r.status_code))
        check("login with email returns same user",
              r.status_code == 200 and r.json().get("user", {}).get("username") == "alice_w",
              str(r.status_code))

        # ---- login with email in UPPERCASE ----
        r = await c.post("/api/auth/login", json={
            "identifier": "ALICE@EXAMPLE.COM", "password": "secret123"})
        check("login with UPPERCASE email 200", r.status_code == 200,
              str(r.status_code))

        # ---- login with username ----
        r = await c.post("/api/auth/login", json={
            "identifier": "alice_w", "password": "secret123"})
        check("login with username 200", r.status_code == 200
              and "access_token" in r.json(), str(r.status_code))
        check("login with username returns same user",
              r.status_code == 200 and r.json().get("user", {}).get("email") == "alice@example.com",
              str(r.status_code))

        # ---- login with username in UPPERCASE (case-insensitive) ----
        r = await c.post("/api/auth/login", json={
            "identifier": "ALICE_W", "password": "secret123"})
        check("login with UPPERCASE username 200", r.status_code == 200,
              str(r.status_code))

        # ---- wrong password fails, both ways ----
        r = await c.post("/api/auth/login", json={
            "identifier": "alice@example.com", "password": "wrongpass"})
        check("wrong password via email 401", r.status_code == 401,
              str(r.status_code))
        r = await c.post("/api/auth/login", json={
            "identifier": "alice_w", "password": "wrongpass"})
        check("wrong password via username 401", r.status_code == 401,
              str(r.status_code))

        # ---- nonexistent identifier fails, both ways ----
        r = await c.post("/api/auth/login", json={
            "identifier": "nobody@example.com", "password": "secret123"})
        check("nonexistent email 401", r.status_code == 401, str(r.status_code))
        r = await c.post("/api/auth/login", json={
            "identifier": "nobody_here", "password": "secret123"})
        check("nonexistent username 401", r.status_code == 401, str(r.status_code))

        # ---- auto-generated username can also log in ----
        r = await c.post("/api/auth/register", json={
            "display_name": "Bob", "email": "bob@example.com",
            "password": "secret123"})
        check("register without username 201", r.status_code == 201,
              str(r.status_code))
        b = r.json() if r.status_code == 201 else {}
        auto_name = b.get("username") or ""
        check("auto username generated", bool(auto_name), str(auto_name))
        r = await c.post("/api/auth/login", json={
            "identifier": auto_name, "password": "secret123"})
        check("login with auto-generated username 200",
              bool(auto_name) and r.status_code == 200, str(r.status_code))

        # ---- old field name is rejected (no silent fallback) ----
        r = await c.post("/api/auth/login", json={
            "email": "alice@example.com", "password": "secret123"})
        check("old email field -> 422", r.status_code == 422, str(r.status_code))

    failed = [n for n, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    if failed:
        print("FAILED:", failed)
        sys.exit(1)


asyncio.run(main())

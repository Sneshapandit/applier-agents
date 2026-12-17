@echo off
rem Opens plain Google Chrome (no automation) on the discovery profile, so "Sign in with Google" works.
rem Sign in to the SECONDARY LinkedIn account, wait for the feed, then close the window.
start "" "C:\Program Files\Google\Chrome\Application\chrome.exe" --user-data-dir="%~dp0sessions\apple_profile" --no-first-run --no-default-browser-check https://www.linkedin.com/login

---
name: setup-whatsapp
description: Set up or check AQL's WhatsApp channel (Meta WhatsApp Cloud API + Tailscale Funnel). Use when the user wants WhatsApp for the bot, or when WhatsApp stops working (expired token, webhook not verified).
---

# Set up WhatsApp for AQL

You run the script; the user does the Meta website parts. Full human guide: `docs/whatsapp-setup.md`. Never ask the
user to paste a secret into the chat: have them type it into the script's hidden prompt (or into `.env` themselves),
and never print, log or commit token / app secret / verify token.

## 0. Look first
Run `tools/setup-whatsapp --check`. If it ends `ALL GOOD`, you are done (report the WARN lines). If it shows
FAIL, jump to the matching step; the other steps are skipped when already done.

## 1. Human-only: Meta (guide them, wait for confirmation of each)
1. developers.facebook.com: log in with Facebook, register as a developer (phone code, email, role).
2. Create an app (type Business) and add the WhatsApp product; on the "WhatsApp Business Platform" card press
   Continue and accept the terms. Meta creates a business portfolio.
3. WhatsApp -> API Setup: note the Phone number ID, the WABA ID, and copy the temporary 24 h token.
4. Same page: add the user's own number as a recipient (code by SMS/WhatsApp, entered by them).
5. App settings -> Basic: App ID and App secret.
Also needed: Tailscale installed and logged in on this machine; a tailnet admin must enable Funnel (the script prints
the link; the user or their admin opens it).

## 2. Run the script (needs a terminal where the user can type)
`tools/setup-whatsapp` asks for the values (secrets hidden), exchanges the token, writes `.env` and
`state/identities.json`, starts Funnel, registers the webhook and sends `hello_world`. If you cannot give the user a
terminal, have them put the values in `.env` (`WHATSAPP_APP_ID`, `WHATSAPP_WABA_ID`, `WHATSAPP_PHONE_NUMBER_ID`,
`WHATSAPP_TOKEN`, `WHATSAPP_APP_SECRET`, `WHATSAPP_OWNER_NUMBER`) and run `tools/setup-whatsapp --yes`.
Restart the bot when asked: Meta verifies the URL against the *running* bot, so it must have the new `.env`.

## 3. Verify
- `tools/setup-whatsapp --check` -> `ALL GOOD`.
- Ask the user to reply to the `hello_world` message; the bot should answer. Look at `bot.log` if not.

## Known problems
- "Failed to resolve host" when registering: brand-new Funnel DNS name; the script retries for ~2 min. Just wait.
- Public URL check 403: bot runs with an old `WHATSAPP_VERIFY_TOKEN`; restart it.
- 403 / signature errors in `bot.log`: wrong `WHATSAPP_APP_SECRET`.
- Error 190: token expired. Clear `WHATSAPP_TOKEN` in `.env`, get a fresh temporary token, re-run the script. A System
  User token (Business settings -> System users) never expires.
- The bot cannot open a chat with free text; only templates until the user writes (24 h window). The test number allows
  5 verified recipients. 1,000 free service conversations a month.
- Anyone mapped as admin in `state/identities.json` has a shell on this machine over WhatsApp: map only the owner.

# WhatsApp setup

AQL talks to WhatsApp through Meta's official **WhatsApp Cloud API**. Meta calls your machine's public URL for every
incoming message (a *webhook*); AQL answers through the API. About 20 minutes, most of it Meta's website.

Short version: do part 1 by hand, then run `tools/setup-whatsapp` and answer its questions.
An AI agent can walk you through it: ask it to use the `setup-whatsapp` skill (`.claude/skills/setup-whatsapp/`).

## What you need

- A Facebook account (Meta requires it for developers) and a phone that can receive an SMS or WhatsApp code.
- A machine running AQL (`.env` set up, bot running) with [Tailscale](https://tailscale.com) installed and logged in.
  Tailscale **Funnel** gives the machine a public HTTPS address without opening any router port.
  A tailnet admin must enable Funnel once (the script prints the link).
- Your own WhatsApp number, to chat with the bot. It does *not* become the bot's number: Meta gives a free test number.

## 1. In Meta's website (only you can do these)

Meta renames these pages often; as of Dec 2026 they're called what's below. Secrets and IDs in the screenshots are
masked as XXXX.

1. Go to **developers.facebook.com**, log in with Facebook and **register as a developer** (phone code, email, role).
   Then **Create App**.

   ![Meta apps list](img/whatsapp/01-apps.png)
2. Pick the use case **"Connect with customers through WhatsApp"** (on an existing app: **Add use cases**). Meta creates
   a business portfolio for you. On the "WhatsApp Business Platform" card press **Continue** and accept the terms.

   ![App dashboard with the WhatsApp use case](img/whatsapp/02-add-whatsapp.png)
3. **Use cases -> Connect on WhatsApp -> Customise -> Step 1. Try it out** shows what the script needs; copy it
   somewhere safe:
   - the **test phone number**, its **Phone Number ID** and the **Messaging account ID** (the WABA ID)
   - a **temporary access token** (Generate token; valid 24 hours; the script turns it into a ~60-day token)

   ![Step 1. Try it out: test number, IDs and token](img/whatsapp/03-api-setup.png)
4. Same page, **Recipient -> add your own number**. Meta sends a code by SMS or WhatsApp; enter it. Up to 5 recipients
   can be verified on the test number.
5. **App settings -> Basic**: copy the **App ID** and the **App secret** (Show).

   ![App settings, Basic: App ID and App secret](img/whatsapp/05-app-secret.png)
6. You don't need to fill in **Step 2. Production setup -> Configure Webhooks** by hand: the script registers the
   webhook through the API. Afterwards that page looks like this, with the **messages** field subscribed:

   ![Configure Webhooks with messages subscribed](img/whatsapp/04-webhook.png)

   Meta warns there that an unpublished app gets only test webhooks. In practice (Dec 2026), messages from numbers you
   added as test recipients in step 4 did arrive while the app was unpublished. Publish the app before anyone else
   writes to it.

Never paste these into chat apps, commits or screenshots. The script reads them without echoing.

## 2. Run the script

```
tools/setup-whatsapp
```

It is safe to re-run and skips what is already done. It:

1. asks for the values above (secrets are hidden) and your own number;
2. exchanges the 24 h token for a ~60-day one;
3. writes `.env` (mode 600) and maps your number in `state/identities.json`;
4. turns on Funnel for the webhook port and prints the public URL (and the admin link if Funnel is not yet enabled);
5. registers the webhook and the `messages` field with Meta (retrying while the new DNS name spreads);
6. sends Meta's `hello_world` template to your number.

When it says to, **restart the bot** so it loads the new `.env` (the bot must be up before step 5: Meta checks the URL).
`tools/setup-whatsapp --yes` runs without questions from values already in `.env`.

## 3. Test

- Reply to the `hello_world` message from your phone. The bot should answer within a few seconds.
- `tools/setup-whatsapp --check` verifies everything read-only: config, token validity and expiry, Meta's webhook
  registration, Funnel, and that the public URL answers Meta's challenge. Exit code 1 if anything fails.
- `bot.log` should show `[whatsapp] webhook listening`.

## Limits to know

- **The bot cannot start a conversation** with free text. Only an approved *template* (like `hello_world`) can open one.
  After you write, a 24-hour window opens in which it can reply freely.
- **Service conversations** (you write first, the bot answers inside 24 h): 1,000 free per month per number (Meta's
  rule as of late 2026; check Meta's pricing page).
- **Test number**: up to 5 verified recipients, and it carries Meta's test branding. For other people or a real
  number, complete Meta's business verification and add a payment method (not needed for testing).
- **Token expiry**: the exchanged token lasts ~60 days. `--check` warns under 7 days left. To renew, take a fresh
  temporary token from API Setup and re-run `tools/setup-whatsapp` after clearing `WHATSAPP_TOKEN` in `.env`.
  To never renew: Business settings -> **System users** -> create one, assign the app, generate a token with
  `whatsapp_business_messaging` and `whatsapp_business_management` (no expiry), and put it in `WHATSAPP_TOKEN`.
- **Admin over WhatsApp is a shell on your machine.** Only map numbers you control in `state/identities.json`.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| "Failed to resolve host" / callback could not be validated | The Funnel DNS name is brand new. Wait 30-60 s; the script retries on its own. |
| Meta says "callback URL or verify token couldn't be validated" and it is not DNS | The bot is not running, or runs with an old `.env`. Restart it, then `--check` (public URL line). |
| Messages arrive but nothing happens; `bot.log` shows 403 / signature errors | `WHATSAPP_APP_SECRET` is wrong (it signs every webhook call). Copy it again from App settings -> Basic. |
| API error 190 / "token expired" | See Token expiry above. |
| Funnel command prints a login.tailscale.com link | Funnel is off for your tailnet: a tailnet admin opens that link and enables it, then re-run. |
| No reply, no error | Is your number in `state/identities.json` (otherwise you are an "unknown", read-only sender)? Is the sender a verified test recipient? Is the `messages` field subscribed (`--check`)? |
| Outside the 24 h window the bot's message fails | Expected: write to it first, or send a template. |

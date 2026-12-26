# DIGIMERZ | Media & Technologies

Auto DMs and comment replies for Instagram and Facebook, for many clients.
You add clients; each one gets a private login, connects their own accounts and manages their own rules.

## 1. Try it on your computer

**Easy way:** install Python 3.10 or newer, then double-click `start-windows.bat` (on a Mac, right-click `start-mac.command` and choose Open).
Your browser opens so you can set your password.

**By hand:** copy `.env.example` to `.env` and set `ADMIN_EMAIL`.

    pip install -r requirements.txt
    python app.py

Open the link it prints to set your admin password. Until Meta is set up you can add demo Pages to try rules.

## 2. Put it online

You need a small VPS with Docker, and the subdomain `digimerg.aiadspro.in` pointing to it.
In your domain's DNS settings add: type **A**, name **digimerg**, value **your server's IP address**.
Your main website at aiadspro.in is not affected.

1. Copy this folder to the server and create `.env`, with `PUBLIC_URL=https://digimerg.aiadspro.in`.
2. Run `docker compose up -d --build`. HTTPS is set up automatically.
3. Run `docker compose logs app` to get your admin password link.

Back up the `data` folder. It holds the database and `secret.key`; without that key every client must reconnect.
Run only one copy of the app.

## 3. Set up Meta

1. At developers.facebook.com, create a Business app with Facebook Login for Business, Messenger, Instagram and Webhooks.
2. Put the app ID and secret in `.env`. If you create a login configuration, choose the User access token type and put its ID in `META_CONFIG_ID`.
   Permissions: `pages_show_list`, `pages_messaging`, `pages_manage_metadata`, `pages_read_engagement`,
   `pages_read_user_content`, `pages_manage_engagement`, `instagram_basic`, `instagram_manage_messages`,
   `instagram_manage_comments`. Pages owned by a business portfolio may also need `business_management`.
3. Enter these addresses in the Meta app:

| Setting | Address |
|---|---|
| Valid OAuth redirect URI | `https://digimerg.aiadspro.in/connect/callback` |
| Webhook callback URL | `https://digimerg.aiadspro.in/webhook` |
| Deauthorize callback | `https://digimerg.aiadspro.in/meta/deauthorize` |
| Data deletion callback | `https://digimerg.aiadspro.in/meta/data-deletion` |
| Privacy policy | `https://digimerg.aiadspro.in/privacy` |

4. Use your `VERIFY_TOKEN` for the webhook. Subscribe **Page** to `messages`, `messaging_postbacks` and `feed`, and **Instagram** to `messages`, `messaging_postbacks` and `comments`.
5. Set `DRY_RUN=false` and run `docker compose up -d` again.
6. Test with your own Page. Then apply for App Review (Advanced Access) and business verification.

Until Meta approves the app, it works only with people who have a role on it. Real clients cannot use it before that.
Read `/privacy` and have it checked before you publish it: it is a starting draft, not legal advice.

## Clients

- **Add:** Clients > Add client, then send them the password link.
- **Forgot password:** press Password link and send the new one. For your own: `python app.py reset manoj.kumar.d.n999@gmail.com`
  (on the server: `docker compose exec app python app.py reset manoj.kumar.d.n999@gmail.com`).
- **Manage:** opens a client's rules and activity so you can set things up for them.
- **Suspend:** stops their login and all their replies. Nothing is deleted.

Clients need a Facebook Page and an Instagram professional account linked to it, with message access for
connected tools allowed in the Instagram app.

## Good to know

- **Follow check** works on Instagram only. Meta may refuse the check until the person sends a message; the app then asks them to type DONE.
- **Story mentions** arrive only from public accounts, or from private accounts that follow you.
- **Phone and email** answers are saved in Results and contacts. Say in your question what you will use them for.

## Updating from an earlier client version

Keep your `.env` and `data` folder and replace the other files. The database is upgraded when the app starts.

## Limits

Meta allows one DM per comment, within 7 days, and follow-ups only for 24 hours after the person replies.
No cold DMs. STOP opts a person out of all automatic replies from that Page, and START opts them back in.

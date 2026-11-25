# x-crm-ai

English · [Русский](readme_ru.md)

Give ChatGPT a company memory it can use across conversations. Save a proposal template once, ask for a revised quote in another chat and download the original when you need it. Hindsight stores documents, original files and extracted facts in PostgreSQL. The **Today** board brings together meetings, deals, follow-ups and two Hermes assistants for staff and customers.

## Install

You need Bash, Git and OpenSSH on your computer, and root SSH access to a Debian 13 VPS. Point your domain at the VPS and allow inbound TCP on ports 22, 80, 443 and 8443. Replace `YOUR-ORG` with your repository owner and `mcp.example.org` with your domain. Your GitHub account needs SSH access to clone a private repository.

```bash
git clone git@github.com:YOUR-ORG/x-crm-ai.git && bash x-crm-ai/scripts/install.sh mcp.example.org
```

The installer sets up Docker and the Compose services, creates or reuses `prod/id_ed25519_deploy` on your computer and installs its public key on the VPS. As root, open `/root/x-crm-ai-first-login.json` on the VPS. It contains the owner’s login and the OAuth client credentials. Store it and the private deployment key outside Git.

## Connect ChatGPT

1. In ChatGPT on the web, open **Plugins → Add (+) → Add custom MCP server**. [ChatGPT plugin catalog](https://chatgpt.com/plugins)
2. Enter `x-crm-ai` as the name. Set **Server URL** to `https://mcp.example.org/mcp`, using your domain. If sign-in fails with **`invalid_target`**, first check that the URL ends in **`/mcp`**.
3. Select **OAuth** and the option to supply your own client credentials. Copy `client_id` and `client_secret` from the first-login file. The token endpoint authentication method is `client_secret_basic`. The scopes are `openid memory offline_access`.
4. Acknowledge the prompt and create the plugin. Under your personal plugins, open **x-crm-ai → Install → Connect**. On the server’s sign-in page, use `username` and `password` from the same file. ChatGPT lists the connection as a personal plugin and calls the server’s MCP tools through it. [OpenAI’s MCP guide](https://developers.openai.com/api/docs/guides/custom-mcp-server)

**Try it across two chats.** In a chat with the plugin enabled, attach a PDF and ask “Save this file as our quote template.” In a second chat with access to the plugin, ask “Find our quote template and give me the original.” The tools `save_file` and `get_file` support PDF, DOCX, TXT and Markdown up to **64 MiB**. Download links under `/files/` expire after ten minutes. Ask for the original again to get a fresh link.

To set a preference across chats, add this under **Settings → Personalization → Custom instructions**. [ChatGPT personalization](https://learn.chatgpt.com/docs/prompting#personalize-chatgpt)

> When I ask you to prepare or revise a quote, find a template or check a previous price, look in x-crm-ai company memory first. When I ask you to save a document, save the original there.

The access token lasts one hour. The `offline_access` scope allows a rotating refresh token with a 365-day lifetime renewed on use. If an older connection configured with only `memory` keeps reporting an expired session, set all three scopes and reconnect once.

## Open the panels

Use the domain you installed. The owner signs in through Authelia. The settings panel and the Today board support **English** and **Русский**. On first visit they use your browser language, with Russian as the fallback. Choose a language at the top of either page to remember it for both panels in that browser.

| Address on your host | What you can do |
| --- | --- |
| `/settings/openai/` | Connect a ChatGPT subscription to Hindsight, choose a model and reasoning effort, inspect or clear memory, monitor the VPS and manage backups |
| `/board/` | Open the Today board, manage calendars and deals, configure Hermes, browse customer knowledge and connect a website catalog |
| `/caldav/` | Sync a calendar using its own credentials |
| `:8443/banks/x-crm-ai` | Open the main bank in Hindsight Control Plane |
| `/portainer/` | Manage containers in Portainer CE |
| `/healthz` | Check the service and release identifier |

To extract facts with your subscription, choose **Connect ChatGPT subscription** in settings, open the OpenAI verification page and enter the displayed code. You can confirm on another device. The panel shows the lifetime reported by Codex. **Get a new code** replaces the pending attempt. **Disconnect subscription** removes Hindsight’s sign-in and restarts it in local mode. Existing memory and originals remain available. This controls server access to your subscription. Manage billing in ChatGPT.

## Calendars, deals and Telegram

The **Team** calendar is ready on first install. Under **Managers**, create a manager and use **Connect a phone** to issue CalDAV credentials. Save them when shown. Issuing another password revokes the previous one. On iPhone, add a CalDAV account in Calendar account settings. On Android, add an account by URL in DAVx⁵. On a wall display, open **Today → Full screen**. The board refreshes every 30 seconds and uses Moscow time. Full screen uses the same owner session.

ChatGPT and Staff Hermes share the Radicale calendars and deal records. Try “Schedule a one-hour meeting with Acme tomorrow at 2 pm,” “Assign the Acme deal to Anna” or “Remind me tomorrow to follow up on the quote.” The assistant resolves names. When archiving a manager, transfer open deals, leads and tasks. Upcoming appointments stay visible until reassigned.

In **Assistants**, sign in to ChatGPT separately for each Hermes profile. In **Model and reasoning**, select the model and effort and choose **Verify and save**. The server tests a tool call before applying the change. **Assistant instructions** lets you edit or restore each profile’s prompt. Saving briefly restarts that assistant and retains its history. Hindsight has a separate model setting on the settings panel.

| Profile | Setup and access |
| --- | --- |
| **Staff Hermes** | Enter the staff bot’s BotFather token and allowed numeric Telegram IDs. Each employee starts a conversation with the bot. Assign their ID to their manager record. Staff can use calendars, tasks, deals, company memory and the catalog. |
| **Customer Hermes** | Use a different bot token. Configure the **Team** calendar’s Telegram recipient for new leads, connect the customer model and wait for the customer bank to be ready. Select **Enable replies to customers** and save. Customers can search the filtered catalog and request an estimate. |

Meeting reminders go out 30 minutes before the event. Tasks and quote follow-ups use their due time. The staff bot sends a board link for new leads. After handoff, customers can continue the conversation and their assigned manager receives updates. Customers see a typing indicator while Hermes prepares a reply. Telegram intake currently handles text. A manager reviews attachments. The registry retains the latest 15 messages for up to 500 leads. Email monitoring is not connected.

## Customer knowledge and estimates

The internal `x-crm-ai` bank holds the originals. The separate `x-crm-ai-client` bank contains reviewed products, factory model numbers, specifications, services, units and price estimates suitable for customers. The connected Hindsight model reads the source documents and tables. An independent review checks the evidence and filters out customer identities, purchase costs, personal discounts and private order totals. The owner can inspect the results in **Customer knowledge**. Customer conversations remain separate as unverified leads.

The server checks for changes every minute. It reprocesses added or changed sources and excludes deleted ones. A revised catalog becomes visible after all sources and saved entries pass verification. The board shows progress, retry counts, prices and reasons for omissions. **Rebuild customer knowledge bank** starts a full review after confirmation and temporarily withdraws the previous catalog. The main bank and originals are preserved.

Customer Hermes has two tools, `search_sales_info` and `estimate_quote`. It can find equipment and installation as separate line items, ask for quantities and have the server calculate the estimate. Try “I need three air conditioners with installation. What options do you have and what would they cost?” Size classes and diameters are specifications. A service that applies to a unit of a given size does not establish that the unit itself is available.

Ordinary selling prices from quotes become rounded ranges around the median, typically ±15% with three or more distinct observations, ±25% with fewer and ±30% for old or undated evidence. Dated observations within 90 days of the newest price take priority. Prices older than 180 days are flagged. Conflicting prices, missing prices and incompatible VAT treatments prevent a complete estimate. Managers confirm the final price and suitability.

## Connect a website catalog

On **Website**, enter the HTTPS address of a site that implements the project’s catalog API. Run these commands on the website server to issue the access tokens.

```bash
python manage.py api_tokens create --user x-crm-ai-reader --name "x-crm-ai reader"
python manage.py api_tokens create --user x-crm-ai-writer --name "x-crm-ai writer"
```

Paste the reader token and save. The panel verifies that the account has read-only catalog access and hides stored tokens. Add the writer token only for owner editing. The current site integration connects over HTTPS with certificate verification disabled for the configured website host.

Published products sync every five minutes or when you choose **Check now**. Set whether website prices include VAT. A failed export identifies the product and field to fix. The customer assistant uses a verified snapshot for up to one hour, then falls back to the quote catalog. An unambiguous matching website SKU with a price takes precedence over a historical range. Website products include a link and an exact unit price. A manager confirms availability and lead time. Staff Hermes and ChatGPT can use `catalog_search`, `catalog_estimate` and `site_reference`.

**Owner edits from ChatGPT.** Enable **Allow website changes from ChatGPT** on the board and enable API writes in Wagtail. Refresh the connection’s tool list in ChatGPT after an upgrade. Look up a SKU or attach an image, then have ChatGPT preview the changes. Each preview shows the price before and after, photos and visibility for up to 15 products. Review the server-generated confirmation text before approving `site_apply`. A plan expires after 30 minutes. A new preview replaces an earlier unconfirmed one. [Website editing skill (Russian)](chatgpt/skills/topclimat58-site/SKILL.md)

For example, ask “Create a hidden draft for SKU TEST-001,” “Set TEST-001 to 41,500 rubles” or “Revert the last plan.” Use a chat attachment or a direct HTTPS image URL for photos. The server checks the result and offers a read-only log for 180 days under **Website**. A rollback requires approval and hides products created by the reverted plan. Restore descriptions and admin-uploaded photos through the site’s own revision history. Use the site admin’s XLSX import for bulk price changes.

## Backups and updates

Under **Server and backups**, view CPU, memory and free disk space, create a backup or download its encrypted ZIP. Daily backups run at **00:00 UTC** (03:00 Moscow time). An archive includes the running release, Hindsight and Authelia databases, original files, calendars, deal records, both Hermes profiles, service configuration, certificates and Portainer. Keep a separate copy of the archive password from `/etc/x-crm-ai-backup/zip.password`.

The defaults are **two local backups** and **90 days in Backblaze B2**. For cloud storage, set `B2_BUCKET`, `B2_ENDPOINT_URL`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and optionally `B2_PREFIX` in `/etc/x-crm-ai-backup/b2.env` (mode `0600`). Use the bucket’s S3 endpoint and a key that can write, read, list versions and delete expired files in the backup prefix. A verified upload precedes rotation.

To restore, choose **Restore from backup**, select an archive on the VPS or refresh the B2 list, then **Verify selected archive**. Check the date and release before typing the confirmation word shown on screen. A full restore replaces live data, accounts and application settings with those from the archive. The service first creates a safety backup and restores to new Docker volumes. On a clean Debian 13 host, use `bash scripts/restore.sh /path/to/backup.zip /path/to/zip.password` after installing the listed prerequisites. [Backup and recovery runbook (Russian)](BACKUP.md)

For an application update, run `bash scripts/deploy.sh mcp.example.org` from the checkout. GitHub Actions calls the same script on pushes to `main` and manual runs from `main`. Set the repository secrets `DEPLOY_HOST` (the VPS hostname) and `DEPLOY_SSH_KEY` (the private deployment key). [Maintainer guide (Russian)](AGENTS.md)

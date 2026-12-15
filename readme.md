# x-crm-ai

English · [Russian](readme_ru.md)

Give ChatGPT a company memory it can use across conversations. Save a proposal template once, ask for a revised quote in another chat and download the original when you need it. Hindsight stores documents, original files and extracted facts in PostgreSQL. The **Today** board brings together meetings, deals, follow-ups and two Hermes assistants for staff and customers.

The team can handle Telegram and MAX conversations, calendars and order files directly in Paseo. [Set up a Paseo workstation](#paseo-workstations)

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

Use the domain you installed. The owner signs in through Authelia. The settings panel and the Today board support **English** and **Russian**. On first visit they use your browser language, with Russian as the fallback. Choose a language at the top of either page to remember it for both panels in that browser.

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
| **Customer Hermes** | Use a different bot token. Configure the **Team** calendar’s notification recipient for new leads, connect the customer model and wait for the customer bank to be ready. Select **Enable replies to customers** and save. Customers can search the filtered catalog and request an estimate. |

For MAX, create two bots in **MAX for Business → Chatbots**. In the staff profile, enter the first token and the allowed numeric MAX user IDs, then choose **Save MAX**. Each employee starts a private chat with the bot. Set **Managers → Team → MAX** to the ID that should receive new leads, or use an existing Telegram notification recipient. Enter the second token in the customer profile. Once the customer model is connected and its catalog is ready, select **Enable replies to customers** and save MAX. XCRM registers the HTTPS webhooks automatically on its public domain on port 443.

Meeting reminders go out 30 minutes before the event. Tasks and quote follow-ups use their due time. The staff bot sends a board link for new leads. After handoff, customers can continue the conversation and their assigned manager receives updates. Customers see a typing indicator while Hermes prepares a reply. The customer bots process text. A manager reviews attachments. The registry retains the latest 15 messages for up to 500 leads. Email monitoring is not connected.

In Telegram and MAX, the first reply to a customer inquiry asks for a phone number or email address. Customers can type their details, share a contact card, or ask to continue in the chat. The bot remembers their choice and any contact details already in the conversation.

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

**Owner edits from ChatGPT.** Enable **Allow website changes from ChatGPT** on the board and enable API writes in Wagtail. Refresh the connection’s tool list in ChatGPT after an upgrade. Look up a SKU or attach an image, then have ChatGPT preview the changes. Each preview shows the price before and after, photos and visibility for up to 15 products. Review the server-generated confirmation text before approving `site_apply`. A plan expires after 30 minutes. A new preview replaces an earlier unconfirmed one. [Website editing skill in the skills directory (Russian)](chatgpt/skills/)

For example, ask “Create a hidden draft for SKU TEST-001,” “Set TEST-001 to 41,500 rubles” or “Revert the last plan.” Use a chat attachment or a direct HTTPS image URL for photos. The server checks the result and offers a read-only log for 180 days under **Website**. A rollback requires approval and hides products created by the reverted plan. Restore descriptions and admin-uploaded photos through the site’s own revision history. Use the site admin’s XLSX import for bulk price changes.

## Backups and updates

Under **Server and backups**, view CPU, memory and free disk space, create a backup or download its encrypted ZIP. Daily backups run at **00:00 UTC** (03:00 Moscow time). An archive includes the running release, Hindsight and Authelia databases, original files, calendars, deal records, both Hermes profiles, service configuration, certificates and Portainer. Keep a separate copy of the archive password from `/etc/x-crm-ai-backup/zip.password`.

The defaults are **two local backups** and **90 days in Backblaze B2**. For cloud storage, set `B2_BUCKET`, `B2_ENDPOINT_URL`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and optionally `B2_PREFIX` in `/etc/x-crm-ai-backup/b2.env` (mode `0600`). Use the bucket’s S3 endpoint and a key that can write, read, list versions and delete expired files in the backup prefix. A verified upload precedes rotation.

To restore, choose **Restore from backup**, select an archive on the VPS or refresh the B2 list, then **Verify selected archive**. Check the date and release before typing the confirmation word shown on screen. A full restore replaces live data, accounts and application settings with those from the archive. The service first creates a safety backup and restores to new Docker volumes. On a clean Debian 13 host, use `bash scripts/restore.sh /path/to/backup.zip /path/to/zip.password` after installing the listed prerequisites. [Backup and recovery runbook (Russian)](BACKUP.md)

For an application update, run `bash scripts/deploy.sh mcp.example.org` from the checkout. GitHub Actions calls the same script on pushes to `main` and manual runs from `main`. Set the repository secrets `DEPLOY_HOST` (the VPS hostname) and `DEPLOY_SSH_KEY` (the private deployment key). [Maintainer guide (Russian)](AGENTS.md)

## Connect a password-protected Paseo workstation by QR

1. On the workstation open the gear in the Paseo plugin, then **XCRM settings → Paseo Relay → Manage**. Choose a free port and select **Link → Set up this computer**. Each workstation uses one port from `17443–17447`. If Paseo has several hosts, select the workstation you want to configure.
2. Select **Create password** and copy the new password. The wizard shows it once. A workstation with an existing password can keep it or explicitly generate a replacement.
3. Select **Connect and restart**. The plugin configures the selected daemon and restarts it. It opens the port once it verifies the running daemon requires a password and uses the expected TLS relay settings. Wait for a connection to appear.
4. On your phone open **Paseo → Add host → Scan QR**. On another computer choose **Add host → Paste pairing link** and paste the **Connection link** shown beside the QR. **Copy** copies the entire link with the password included. The QR and link stay visible until you close the dialog. Use **QR with password** with the saved password to display them again later.

To change the password, find **This computer** in the relay list and select **Generate new password**. The same action is available on the current workstation under **XCRM settings → Workstations**. Copy the new password, then select **Change password and restart** to apply it. The previous password works until the change takes effect. Use the new QR to reconnect devices.

Directors and integrators can manage ports in the plugin. The owner can also use `/board/#relay` even if a workstation is offline. **Disable** closes existing connections to that workstation. Open **Configure** to enable it again.

The relay uses `MCP_PUBLIC_DOMAIN` if configured, otherwise the primary hostname. If you deploy a separate gateway, set `PASEO_RELAY_BIND_IP` to the application server’s GRE tunnel address during bootstrap and forward these five TCP ports using `x-crm-ai-relay`. The default bind is loopback. Caddy reuses the site's certificate. The `calendar_data` backup includes workstation assignments.

## Invite a customer to Telegram or MAX by SMS

On the XCRM web board, connect the customer bot in **Assistants**, then open **SMS**. SMS.RU requires an `api_id`. SMS Aero requires the account email, API key and sender name. Select **Send invitations through this provider** and **Verify and save**. Verification reads the balance without sending a message. The board keeps a separate account for each provider. Leave a saved key blank to retain it.

- In **Customers**, choose **Message customer** on a card, check the number and select the messenger. The form suggests a number when the customer has shared a single phone contact in their linked conversations. Starting the bot links the conversation to that card. The review shows a conflict if the conversation already belongs to another customer.
- In the recording summary chat, select **Customer materials**. The form can use the customer-facing draft from the summary. Review it, add links or up to five files of 8 MiB each, then confirm the number. The service sends the SMS invitation and the bot sends the reviewed materials once the customer opens the conversation.
- Ask a Paseo agent to send someone a link to the bot. Employees also see the invitation on matching inbound Telegram and MAX messages. The suggestion uses the number in the request or a contact supplied in a nearby message. If the recipient is unclear, enter the number in the form.
- Refresh the tools on the XCRM connection in ChatGPT. The owner's `prepare_bot_invitation` tool prepares a 30-minute proposal. After confirming the recipient and messenger, `send_bot_invitation` sends the SMS. The owner can also open the proposal's web form to include files.

The SMS link lasts seven days and binds to the first private conversation that opens it with the selected customer bot. The review shows provider acceptance, bot activation and delivery progress. An ambiguous send is never automatically repeated.

To add a provider, implement `Provider.verify` and `Provider.send` in `workspace/sms_providers.py`, declare its `fields`, and register the adapter in `PROVIDERS`. Add new field labels to both `panel_i18n/board.*.json` catalogs. The admin form uses that schema, and fields of type `password` are write-only. Return a `Receipt` with status `accepted`, `failed` or `unknown`.

## Summarize an Android recording in Paseo

1. On the intended Paseo host open **XCRM settings → Workstations → This computer → Audio from Android**. Choose **Local · GigaAM v4** (the default) or **Attach original**.
2. Select **Connect a phone**. Open the single-use link in Android Chrome within ten minutes, then select **Install app** in Chrome. The Russian-language share target is available at `/paseo/audio/`.
3. Share one M4A, MP3, WAV or 3GP recording from the recorder or file manager to **В Paseo** and confirm. The web app also has a file picker. Recordings up to 128 MiB wait up to 24 hours for the paired workstation. You can close the page after the upload.
4. Open the resulting chat on a Paseo client connected to that host. Codex is asked to summarize the topic, decisions, owners and deadlines in Russian.

Local recognition requires Codex and `uv` on the daemon's PATH. The first job installs the Python 3.11 environment and downloads pinned GigaAM v4 weights. Recognition runs on the workstation CPU and accepts recordings up to two hours. The chat receives the transcript as a text attachment. [Install uv](https://docs.astral.sh/uv/getting-started/installation/) · [GigaAM v4 model](https://huggingface.co/ai-sage/GigaAM-v4).

**Attach original** preserves the recording in the new workspace and adds it to the agent's prompt as a native file attachment. The agent's audio capabilities determine whether it can summarize the recording. The workstation needs Paseo and its configured Codex provider for this mode.

Each upload keeps the mode in effect when received. Pairing another phone replaces the previous pairing. **Disconnect phone** revokes access. XCRM removes its temporary audio copy after chat creation or queue expiry.

## Paseo workstations

The XCRM plugin follows the language each person selects in Paseo. It supports English and Russian, with English as the fallback. Switching languages updates open screens and sidebar labels. Customer messages and saved document summaries stay in their original language.

### Edit the website on a workstation

Directors and integrators can open **Products → Site → Edit website** to change the storefront code. The selected Paseo daemon needs Git, Codex and a local Docker engine with Compose v2. Each new chat receives permission to test its own preview. The employee approves the tested revision before deployment.

To prepare the workstation, open **Products → Site → Set up host · Full Access**. A separate Codex chat checks Git, Docker and free space. With this access it can install and start missing components. Paseo checks the Linux engine and Compose before downloading the source. If setup fails, open **Diagnostic chat · Full Access** on the preview card. The chat receives the failed step and error code. Paseo automatically retries interrupted Python image downloads.

Before downloading a backup, Paseo runs Python in a disposable container with networking disabled. On Windows the diagnostic chat receives a summary of virtualization components and Docker settings. If WSL, Windows features or the virtualization backend need changes, the chat presents a plan, its impact on existing VMs and how to roll it back. It asks for your approval before applying the plan and asks separately before restarting the host or shutting down a VM.

1. In the XCRM owner web panel, open **Board → Site → Paseo website editor**. Enter the GitHub URL or `owner/repository` and a repository-scoped PAT with **Contents** and **Actions** read/write. Select **Check connection**, then **Save**. Both fields are masked and remain blank when re-opened. All connected workstations use this setting.
2. On the same tab, **Website backups in Backblaze B2** accepts the bucket, prefix (usually `topclimat58-site/`), key ID, a separate **Read Only** application key and the archive’s `SITE_BACKUP_PASSPHRASE`. XCRM verifies the actual key capabilities before saving. Write, delete and administrative permissions cause rejection. The credentials stay in the private XCRM registry.
3. In **Products → Site**, choose **Edit website**. Use **Start preview** to open a chat for your change. Each task gets a fresh copy of the GitHub default branch, its own MySQL database, media and loopback URL. The agent checks migrations, tests and the affected page at desktop and mobile sizes in Chromium. Open the preview on the computer running the daemon. XCRM checks B2 for the latest backup for each new preview. To choose another archive, open **Backup · Latest**, pick a date (UTC) and press **Select** before starting. On an existing preview, use **More → Change backup → Restore to preview** or request a date in the chat. The preview restores the database and media, displays the archive timestamp and preserves code edits. Regular rebuilds use the same archive. The workstation reuses a local copy after verifying its version and checksums. Without a B2 connection the preview uses the repository seed. [Backup skill](chatgpt/skills/topclimat58-site-backup/SKILL.md)
4. Under **Products → Site**, open **More → Details and changes** to review the diff. Choose **Approve version** and confirm the displayed commit. XCRM pushes that commit to the default branch and dispatches **Deploy to Beget** on its release tag. The preview card shows deployment status. The account must be allowed to push under the repository's branch rules. Confirming **More → Delete preview…** archives its chat in Paseo, then removes its local containers, data and working copy.

During a download, the preview card shows Git objects or backup bytes received, transfer speed and the estimated time left for the current phase. The backup total appears once the sizes of both the database and media are known. Until then the bar tracks the current file. The workstation reuses Git objects for the same repository and registration. XCRM reads up to three ranges of the selected B2 archive in parallel.

Paseo retries interrupted transfers automatically, with a delay of up to two minutes between attempts. You can close the preview panel. The workstation remembers the selected backup and resumes the download from its saved position. Git keeps completed packs and retries the interrupted pack. If backup verification fails, Paseo downloads the same version again up to twice. After three failed checks the preview card suggests choosing another archive. Your existing preview and draft remain available.

Use the existing product editor or import for individual prices, photos and specifications. [Website code skill](chatgpt/skills/topclimat58-site-code/SKILL.md) · [Catalog content skill](chatgpt/skills/topclimat58-site/SKILL.md)

### Connect a workstation and install updates

1. Install Paseo Desktop 0.18.0 or later and Git on the daemon host. Under **Settings → Plugins**, enable plugins, enter a URL such as `https://mcp.example.org/paseo/xcrm-office.git` in **Plugin source** and select **Install plugin**. Use your company’s domain.
2. Open **Customer conversations**. On first use, enter the server and a name for this PC. Owners choose the workstation profile and confirm the eight-digit code through the existing owner login. Employees select **I have an invitation** and enter their personal, single-use invitation. A director or integrator can issue one for 15 minutes. To add another PC for the same employee, select **Invite to workstation** on their row.
3. Once connected, open the gear on **Today** or **Customers** to reach **XCRM settings**. Use it to test the workstation, issue invitations, change sign-in settings or revoke access. During pairing, **Back to sign-in settings** returns to the sign-in form.

Give each employee their own OS profile and Paseo daemon. Phones and other clients paired to that daemon act as its registered XCRM user. Directors and integrators have full access. The workstation profile determines which jobs the PC can run. Signing in again as the same employee in the same OS profile keeps the workstation and its jobs.

For subsequent releases, open **Plugins → Installed → Updates** and select **Update** for **XCRM**. To migrate a directory installation, remove its entry from Paseo once and install from the URL. The workstation sign-in and local file queue live outside the plugin installation. A ZIP is also available at `/paseo/plugin.zip`.

### Direct messages to Telegram and MAX work accounts

Customers can message an ordinary work account. To have Hermes answer all guests, open **Assistants → Work accounts** on the owner board and enable **Automatically reply to guests** for the relevant messenger. Hermes answers pending messages in unattended conversations and replies to new guests. The setting survives a restart. Enable it again when replacing the account registration.

A staff reply in Paseo pauses Hermes for the duration of the staff member's active window. If automatic replies were enabled, they resume when the last sender window closes or expires. Explicit manual mode and a native messenger reply keep the conversation paused. Use the switch above the composer to hand it back to Hermes.

For Telegram, open **Assistants → Work accounts → Telegram** on the owner board. Enter your `api_id`, `api_hash`, phone number, Telegram code and two-step password if required.

For MAX, sign in as owner and open **Paseo → XCRM settings → MAX on this PC → Manage connection**. Start Docker with Linux containers. Select **Start MAX on this PC**, optionally enter allowed chat IDs and select **Sign in by QR code**. Scan the code in the devices section of MAX on your phone. Enter the two-step password in Paseo if prompted. XCRM switches to this PC after sign-in. Using the same account preserves allowed conversations and the guest setting. Keep Docker and the Paseo daemon running. The local Docker volume holds the MAX session and delivery journal outside VPS backups. **Disconnect MAX on this PC** removes the local session. Section 4.3.7 of the MAX agreement requires special permission for this form of automation. [Telegram API IDs](https://core.telegram.org/api/obtaining_api_id) · [MAX agreement](https://legal.max.ru/ps)

Before using AI drafts or automatic replies with Telegram data, check whether an exception applies under section 1.5 of the API terms. Telegram prohibits use of platform data for AI deployment and says exceptions may be granted with each relevant user's explicit, informed and continued consent for the specific content and chat. The Paseo switch controls the reply mode. [Telegram API terms](https://core.telegram.org/api/terms) · [Telegram content licensing terms](https://telegram.org/tos/content-licensing)


You can also sign in to Telegram from the VPS terminal.

```bash
cd /etc/x-crm-ai-stack
docker compose stop work-accounts
docker compose run --rm --no-deps work-accounts login telegram
docker compose up -d work-accounts
```

The default receives new direct messages from people on the account. For an account with both business and personal contacts, repeat `--chat ID` at login to include only selected conversations. To disconnect, stop the service, run `docker compose run --rm --no-deps work-accounts disable telegram`, and start the service again. This removes the selected local session. Device access can also be revoked in the messenger app.

CRM history begins when the connector receives messages. Events already in the journal resume after a restart. On reconnect, MAX recovers messages for known conversations or conversations selected in Paseo. The first message from a new MAX customer during an outage depends on the messenger delivering its event.

Employees can open attachments in the conversation. The reply worker receives up to 32 recent messages, captions and attachment names from that conversation. A password entered as normal message text can appear in that conversation's model input.

### Customer conversations

In **Customer conversations**, the icon beside each name identifies Telegram or MAX. Replies go back to the customer through the same bot.

Customer photos and documents from Telegram and MAX appear beside their captions in the conversation. Select a thumbnail to open the full image or select a document to download it. The limit is 20 MiB per incoming file.

Use the paperclip beside the reply field to attach a finished invoice or another file up to 8 MiB. Add an optional caption and select **Send**. On a phone, choose the file on the upload page and return to the conversation to send it. After the messenger confirms delivery, the filename appears in the transcript. You can download the original there and from the linked customer’s files.

A new customer chat stays in the XCRM inbox while Hermes gathers the details. A request ready for a manager, a request to speak to a person, an assignment or a manual takeover releases the saved conversation to Hindsight. Opening a chat alone keeps it in the inbox. Subsequent messages are indexed together when manual handling ends, on a new handoff, or after 15 quiet minutes. XCRM keeps the chat ID throughout. A director or integrator can link its verified customer and project later. Linking does not re-index earlier messages. XCRM indexes messages from customers, staff and Hermes in the private Hindsight bank `x-crm-ai-correspondence`. **Details → Search conversation memory** finds the original messages by wording or meaning. Before anything from a conversation enters the corporate bank, a separate filter reviews each message and supported attachment. It can select business topics, amounts, quantities, dates and model codes that the source mentions. XCRM writes those fields with the speaker and a reference to the original message. A message that asks the assistant to change its rules contributes only a record of the exchange. If review is unavailable, the corporate update waits and retries. The original bytes of a delivered file remain available for explicit download.

**Awaiting attention** is a shared queue for sales staff, directors and integrators. It lists new conversations without an assignee. Requests for a person appear first, including those from customers who already have an assignee. When Hermes is handling the conversation, it acknowledges requests for a person and tells the customer that a manager will join the chat. In ordinary conversations, Hermes adapts its tone and level of detail to the customer.

- **Open a queue item.** While one manager reads the conversation, it disappears from their colleagues’ queue. Closing it without replying makes it available again. The employee whose reply the messenger confirms becomes the assignee.
- **Dismiss a request.** Select **No action needed** on the card to clear it for the whole team without messaging the customer. The conversation keeps its history and assignee. A fresh request for a person puts it back in the queue.
- **Reply or hand back to Hermes.** Hermes or the current operator keeps responding while you read or draft a reply. **Send** sends your reply and takes over, including from a colleague. The switch beside the reply field lets you take over before sending or return the conversation to Hermes. Hermes resumes pending replies when the operator closes their last takeover window or its connection expires. A model failure triggers a short acknowledgement. Check the conversation when delivery is unconfirmed.

The badge next to **Customers** opens conversations with unread incoming messages. Viewing the latest messages updates the read position across that person’s workstations. The reply field stays at the bottom and the top back arrow returns to the list. Use the pin to add a sidebar shortcut under **Pinned**. **Recent** lists the last five conversations you took over manually or by sending a reply.

### Customers, agenda, products and order files

**Customers** shows external customers whose role is supported by source documents in the corporate Hindsight bank. Open **Details** in a conversation to link a card, see the assignee or send a job to a particular workstation. Employees see their assigned conversations and the linked customer cards.

The directory scans every corporate original and recorded deal, including quote recipients, incoming enquiries and explicit customer fields and tags. A second model call verifies new candidates against their source. Prospects and customer aliases carry separate labels. Source evidence links alternate names and exact mailboxes to the same customer. **View evidence** opens the exact passage or customer field. The private incremental index stores source positions and is refreshed after changes to documents or group membership.

Open **Customer files** on a customer card and select the original filename. PDFs open in the browser. Word documents and spreadsheets download with their saved names. Directors and integrators can also open attachments matched to the customer's entry in a quote recipient list. Unresolved filenames appear under mentions. Employees can open files for their assigned orders and linked projects. Project cards offer the same action under **Project files**.

Under **XCRM settings → Our companies**, directors and integrators list the organization’s legal entities and sole traders, their aliases and optional tax IDs. All workstations use these settings. Archive documents show the direction of trade when the source identifies the parties in fields or prose. A supplier invoice received for a group member counts as a purchase. An explicitly named client of a group member is on the sales side.

**View evidence** shows supporting passages from the corporate documents. A director or integrator can attach a document to a named project and link that project to an assigned conversation. New file versions uploaded through that conversation inherit the project scope. The project card shows its Hindsight mental model, refresh time and evidence. Use **Find facts** to search the project by topic and event date, or **Summarize** to compare its sources. The corporate retain mission distinguishes proposals, approvals, payments and completed work. Signed internal retain and consolidation events invalidate the customer directory cache.

Directors and integrators can open **Customers → Project archive** to search the reviewed project archive by site, customer or document name. Each project lists its sources. A blank customer means the buyer has yet to be identified. **Needs review** shows which documents still need identification and why.

The database stores the retrieval profile alongside its vectors. The server image includes both CPU embedding models. The [migration instructions (Russian)](readme_ru.md#hindsight-search-migration) describe preparation, atomic activation and rollback.

**Today** shows the day or week, meetings, tasks, deals and inbound requests. Open a request to jump to its conversation. Directors and integrators can filter by employee and link an existing calendar or create a personal one under **XCRM settings → Employee calendars**.

Open **Products** in the Paseo sidebar and choose a catalog section to see its products. Each section shows how many products match the current search and publication filter. Search covers the entire catalog and opens the section directly when it contains all matches. Choose **All sections** to return to the list.

Each row shows the product photo when available. Select a published product’s name to visit the storefront or the pencil to open its Wagtail edit form. **Edit name and price** saves those fields directly. The checkbox publishes the product or takes it off the storefront immediately. A blank price means price on request.

To import products, choose **Products → Add product**, paste up to 15 supplier links and optionally add one comment for the whole batch. A new Codex chat opens on the connected workstation. Below the agent’s reply, tick the products you want and confirm the selection. You can reopen the list with **Choose products** by the message field. Confirming there returns you to the import chat. If the agent stops before it finishes, **Continue import and verification** resumes the same selection. The list includes SKUs, prices, sources and publication status and marks existing SKUs. The agent creates each selected product through the site API, reads it back and opens its storefront page from the workstation if published. You can ask for drafts in the comment.

For recurring supplier updates, select **Attach Excel price list** and choose an .xlsx file up to 32 MiB. The form counts the visible sheets and asks which to process. Search by sheet name and tick the sheets you want, or choose **Select only the 6 MDV sheets** for RAC inverter, RAC on-off, Multi, PAC on-off, PAC ERP inverter and Зимние комплекты. Changing the search preserves your selections. Choose **Start processing**. The import reads the recommended retail price in rubles for the full kit identifier or individual model. Review the sheet, row and price changes in the chat. Select all changes or just the price updates, then **Apply selected**. The review identifies conflicting supplier prices for the same SKU. Each new workbook is compared with the current website catalog, including drafts.

Import can create missing brands, colors and numeric or text attributes together with the selected products. The selection shows these dictionary changes before confirmation. New colors require a known HEX code; new attributes stay hidden in filters until the owner enables them. Validation errors are returned before saving the selection. If a dictionary changes after approval, correct it and retry the same import; changing approved product fields requires a new import.

Choose **Add with Full Access** to allow Codex to read and change files, run commands and use the network on that workstation for this chat. **Add with approval prompts** starts a chat with the standard permissions. Both modes ask you to confirm the products before creating them.

The owner chooses who can make these changes under **XCRM settings → Website product permissions**. Directors, integrators and sales staff are selected by default. All registered employees can browse the list. Website and XCRM write access must both be enabled for quick edits, and the Wagtail pencil uses the employee’s own website account.

Run a workstation check under **XCRM settings** and open the sample invoice PDF. It contains fictional line items and is clearly marked as a training document with no payment due. Drawing export requires Windows, a running AutoCAD session, the local `autocad` MCP configured in Codex and Python 3.11 or later. The job exports the conversation’s latest attached DWG of up to 8 MiB to PDF. To send the result to the customer, select the project under **Reply options** and press **Send**. Jobs wait for their named workstation to reconnect. The workstation list shows online status and last contact.

**XCRM server resources** refreshes every 30 seconds or when you press **Refresh**. Below the server totals, each XCRM container shows its share of total host CPU, memory use and writable-layer size. The bars show these values as percentages of the server’s total CPU, RAM and disk capacity. Mounted volumes and images are excluded from the per-container disk figure. A dash means that the metric is unavailable.

Select **Open agent chat** in conversation details or link an existing Paseo workspace through its **Order files** panel. PDFs and DWGs of up to 8 MiB each saved in the linked folder are automatically added to the order. Each DWG also gets a PDF of its current layout. Hindsight stores the versions for everyone with access to the order, including colleagues on other PCs. Pending transfers resume when the workstation reconnects. **Open local agent** starts a separate Codex session on the assigned PC.

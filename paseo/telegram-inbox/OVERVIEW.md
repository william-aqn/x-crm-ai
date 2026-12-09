# XCRM for Paseo

XCRM brings the team’s schedule, customer conversations and customer records into Paseo. It follows the language selected on each device. English and Russian are available. Customer messages, document summaries and filenames use their original language.

Use the paperclip in a customer conversation to attach an invoice or another file up to 8 MiB, optionally add a caption, and select **Send**. After the messenger confirms delivery the original is available in the transcript. Once a request is handed to a manager or taken over manually, **Details → Search conversation memory** searches the private Hindsight archive of customer, staff and Hermes messages.

**Today** shows meetings, tasks, deals and incoming requests for a day or a week. Meetings use CalDAV. Tasks and deals use the shared XCRM registry. Directors and integrators can see the whole team, link employee calendars and use the staff Hermes assistant.

**Customer conversations** shows messages from the customer-facing Telegram and MAX bots. The icon beside each name identifies the messenger that receives your reply. You can read and draft while Hermes or a colleague replies. Select a department under **Reply options**, then **Send** to take over. The switch beside **Hermes is replying** lets you take over manually or hand the conversation back. When you close your last takeover window, Hermes can resume pending replies. Pin a conversation to add a sidebar shortcut. **Recent** lists the last five conversations you took over.

**Awaiting attention** shows unassigned conversations and requests to talk to a person. While one manager reads a queued conversation, it disappears from the others’ queues. Closing it before replying makes it available again. When the messenger confirms a reply, the employee who sent it becomes the assignee. **No action needed** clears the request for the team. A fresh request for a person puts it back in the queue.

**Customers** shows customer cards, summaries and evidence from the corporate Hindsight bank. Directors and integrators can link a card to a conversation. Employees see their assigned conversations and linked customers.

**Products** shows the website catalog with thumbnails and filters for published and unpublished products. A published name opens the storefront. The pencil opens Wagtail. Authorized staff can edit the name and price in the list and toggle publication with the checkbox. The owner selects the roles under **XCRM settings → Website product permissions**.

**Add product** opens a new Codex chat on this workstation for up to 15 supplier links and a shared comment. Tick the products to create below the agent’s reply. **Choose products** by the message field reopens the list. The agent checks the saved cards and opens each published page from this workstation.

To update RUB retail prices, choose **Attach Excel price list**. Select sheets by name, use the search filter or choose **Select only the 6 MDV sheets**. Choose **Start processing**, then review the new products and price changes with their source sheets and rows and confirm the changes you want.

Choose **Add with Full Access** to grant file, command and network access for the new chat, or **Add with approval prompts** for the standard mode.

Open the gear on **Today** or **Customers** for **XCRM settings**. Here you can check server disk space, CPU, memory, jobs and workstation status. The container table shows each XCRM container’s share of host CPU, memory use and writable-layer size. Owners confirm their sign-in code in the browser. Employees use personal single-use invitations. Windows stores the workstation credential using DPAPI. Paired devices share the registered workstation’s XCRM permissions. A director or integrator can configure **Paseo Relay** and pair a device with a QR code or a connection link. Save a newly generated password when the wizard displays it.

Under conversation details, **Open agent chat** creates an order workspace on the selected computer. Use **Order files** to link an existing workspace. New or updated PDFs and DWGs in a linked folder upload to Hindsight automatically. Existing files in a newly linked folder upload when they change. AutoCAD exports the current drawing layout to PDF. Each file can be up to 8 MiB. Pending uploads resume when the workstation reconnects. An operator chooses which project file to send to the customer’s chat.

Under **XCRM settings → Workstations → This computer → Audio from Android**, choose a mode and pair your phone. Open the single-use link in Android Chrome and install **В Paseo**. Share one M4A, MP3, WAV or 3GP recording from the recorder to create a chat. In local mode GigaAM v4 recognizes speech on the workstation and Codex summarizes it. This mode requires `uv`. In **Attach original** mode the chat receives the original file.

Paseo 0.18.0 or later and Git on the daemon host are required. The plugin is available at your organization’s HTTPS address under `/paseo/xcrm-office.git`. Updates appear under **Plugins → Installed → Updates**. A local agent requires a configured Codex CLI. DWG export requires Windows, Python 3.11 or later, a running AutoCAD session and a local stdio MCP named `autocad` in Codex with the drawing and PDF plotting tools. The workstation generates a sample invoice locally for viewing.

## Website changes

Directors and integrators can open **Products → Site → Edit website → Start preview**. The owner connects the site repository on the Site tab in the XCRM web panel. The workstation receives the code automatically. The owner connects a read-only B2 key and the archive passphrase on the same tab. The workstation fetches the latest database and media backup by default. Choose a dated backup before starting a preview or use **More → Change backup** on an existing draft. Ask the chat to refresh the site backup to get newer data. Docker runs the preview, MySQL and Chromium on the daemon computer. Describe the change in chat, open the local preview and approve the tested commit in Products to start Deploy to Beget.

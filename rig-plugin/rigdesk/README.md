# rigdesk — the Rig plugin for RigDesk PCs

A thin bridge between Rig agents and RigDesk PCs. RigDesk is AGPL-3.0, source at
https://github.com/deussalo/rigdesk; this plugin talks to it over HTTP only.

## Install

    rig plugin add <rigdesk checkout>/rig-plugin/rigdesk

Then name each PC in Rig's settings (`plugins.rigdesk`):

    {"pcs": {"deus": {"url": "https://deus.<tailnet>.ts.net",
                      "token_file": "~/.rig/rigdesk/deus.token",
                      "client": "acme"}},
     "for_fleet": true}

`url` is the PC's agent API as `tailscale serve` publishes it; `token_file` holds the agent-API token the
install line set on that PC (`chmod 600`). `POST /x/rigdesk/token {"pc": "deus", "token": "..."}` keeps a token
in such a file (`~/.rig/rigdesk/<pc>.token`) and answers its path. With `for_fleet` off, only graphs and agents whose
`mcp_servers` name `desk` reach the tools.

## Stock RustDesk PCs

A PC running unmodified RustDesk (1.4.0 or later) can be handed to an agent too, with no RigDesk on it. Rig runs
`rigdesk-bridge` for it on this host: a headless RustDesk client that logs in to the PC by direct IP over the tailnet
with the PC's permanent password and serves the same agent API on loopback.

On the PC, in RustDesk's settings:

* Security → **Enable direct IP access** (port 21118), and **Use permanent password** with a password set, for
  unattended access; with no password kept in Rig, an agent joins only by the person's Allow (see `desk/request`);
* the PC on your tailnet (Tailscale installed and signed in). No public RustDesk server is used, unless an agent's `desk/connect` asks for relay `"public"`.

On the Rig host, put `rigdesk-bridge` on `PATH` (or name it as `bridge_bin`): CI builds it as the
`rigdesk-bridge-linux-x64` artifact of the `stock` workflow. Keep the PC's password in a 0600 file, and a token of
your choosing for the local API in another (`POST /x/rigdesk/token` keeps one), then name the PC:

    {"pcs": {"front": {"url": "http://127.0.0.1:21120",
                       "token_file": "~/.rig/rigdesk/front.token",
                       "client": "acme",
                       "stock": {"peer": "front.<tailnet>.ts.net",
                                 "password_file": "~/.rig/rigdesk/front.password"}}}}

A phone running RigDesk with Rig Assistant set up is asked `desk/request` in one tap (see `desk/request`), and linking
needs no setting. The phone's Rig Assistant hello says the RustDesk ID its RigDesk shows and its own tailnet address. The
entry whose `stock.peer` is that address is that phone. Where no phone says the entry's address, the phone Rig Assistant
names as the entry is (`moto-g57` in both) is that phone: a phone on mobile data can hold a carrier address in
100.64.0.0/10 beside its tailnet one, and its hello then names no address, or the carrier's. An entry may still name `"login_id"` or `"id"`
outright, and that ID wins. Two phones saying one ID link neither: Rig does not guess. Each stock PC's row on the RigDesk page, `desk/pcs` and
the `rigdesk.pc_one_tap` state say whether it is linked: `ready`, `assistant_offline` (the phone's Rig Assistant is not
connected, so RigDesk on the phone is asked instead, seen only while its screen sharing is on) or `no_link_match`.

Each stock PC needs its own loopback port. Rig starts `rigdesk-bridge` with the plugin, restarts it if it exits, and
writes its output to `bridge-<pc>.log` in the plugin's state directory. It connects to the PC when the agent first
acts and leaves after ten idle minutes, so the PC shows a RustDesk session only while the agent works.

The **RigDesk** tab stands in for the viewer: **share** mints a one-use link (copied to the clipboard)
to give an agent for `desk/join`, and **hand over**, **stop**, **block**, **unblock** and **end share**
act as the viewer's buttons do.

### Three parts: the PC, the bridge, the GUI

* **The PC** runs stock RustDesk, as above.
* **The bridge** (`rigdesk-bridge`) holds the one RustDesk session to the PC. It serves the agent its tools and, with a
  viewer port, relays the same session to people watching. It is headless; Rig runs it beside itself for each stock
  PC, and it can as well run on another machine, which Rig then reaches by its tailnet URL.
* **The GUI** (the RigDesk app: Linux build `rigdesk-linux-x64` of the `linux` workflow; Android to come) dials the
  bridge, never the PC, so it needs neither a route to the PC nor the PC's password.

To let GUIs attach, give the stock PC a viewer port and a password file of its own, then publish both of the bridge's
loopback ports on the tailnet from the bridge's machine:

    "stock": {"peer": "front.<tailnet>.ts.net", "password_file": "~/.rig/rigdesk/front.password",
              "viewer_port": 21128, "viewer_password_file": "~/.rig/rigdesk/front.viewer"}

    tailscale serve --bg --tcp 21128 tcp://127.0.0.1:21128      # the picture, for the GUI's connection
    tailscale serve --bg --https 8460 http://127.0.0.1:21120    # the agent API, for the GUI's agent panel

In the GUI, connect to `<bridge machine>.<tailnet>.ts.net:21128` with the viewer password. In the remote tab,
**Set up agent host** takes `https://<bridge machine>.<tailnet>.ts.net:8460`, the PC's token and its name in Rig, kept
per peer on that device. The panel shares the desktop with an agent, hands input over, blocks, ends the share, shows
the owning agent and its actions, and sends a note (text plus an annotated still from `/frame`) to the agent.

Every click, wheel turn and key from a GUI passes the bridge: while the agent holds input, the first one takes it
back before it reaches the PC, and the pointer merely crossing the picture is kept from the PC, so watching never
disturbs the agent. **Stop** (the panel's button, or Ctrl+Alt+Esc in the GUI) takes input back at once and interrupts
the owning agent's current Rig turn, as the operator's interrupt does; its next desk call's refusal says why. While a GUI watches,
the bridge asks the PC for a watchable picture (balanced quality, 30 fps), and for a lean one (5 fps) otherwise.

### By RustDesk ID, through our own ID server (no Tailscale on the PC)

A PC that is not on the tailnet is named by its RustDesk ID instead of a `peer`. It registers with our own ID server
(`hbbs`) and the bridge meets it on our relay (`hbbr`); no public RustDesk server is used. hbbs vouches for the PC's
key, so the session is encrypted end to end by RustDesk's key exchange, and a PC whose signed identity does not verify
is refused, never used in the clear.

On the Rig host, run hbbs and hbbr (rustdesk-server 1.1.16 or later) with the key required, hbbs naming the relay by
the address PCs reach it at, and open TCP 21115-21117 and UDP 21116 to the internet:

    hbbs -r <public address>:21117 -k _        # writes id_ed25519 and id_ed25519.pub in its working directory
    hbbr -k _                                  # same working directory, so the same key

Name the server once in Rig's settings; its address lives there and nowhere in this repo:

    {"id_server": {"host": "<public address>", "key_file": "~/.rig/rustdesk-server/id_ed25519.pub"}}

The **RigDesk** tab then shows the server's health (hbbs and hbbr, each probed with a TCP connection every 30 s, also in
`rig status`) and **add a PC**:

1. It gives one line for an administrator PowerShell on a Windows PC. The line fetches `install/stock-rustdesk.ps1` at a
   pinned commit, checks its SHA-256, and runs it with this server's config string: it installs stock RustDesk (pinned,
   checked), points it at the server, sets a fresh permanent password and prints the PC's ID and that password.
2. Enter a name, the ID and the password in the form. `POST /x/rigdesk/pc` keeps the password and a fresh bridge token in
   0600 files under `~/.rig/rigdesk/`, picks a free loopback port, and answers the PC's settings entry, which the page
   writes under `plugins.rigdesk.pcs`; Rig starts its rigdesk-bridge within seconds. The password never enters settings.

A PC on another OS: in RustDesk → Settings → Network → ID/Relay server, **ID server** `<public address>` and **Key**
the contents of `id_ed25519.pub`, Relay and API empty; under Security, **Use permanent password**. Then add it with the
form as above. Settings written by hand take the same shape:

    "pcs": {"front": {"url": "http://127.0.0.1:21122", "token_file": "~/.rig/rigdesk/front.token", "client": "acme",
                      "stock": {"id": "123456789", "password_file": "~/.rig/rigdesk/front.password"}}}

The bridge always takes the relay (it runs beside hbbr, so a hole punch gains nothing). Its log names why a connection
failed: the ID never registered, the PC is offline, or the key differs from hbbs's.

Known limits against a RigDesk PC:

* `shell` runs in RustDesk's own terminal, which the PC must allow (`enable-terminal`, on by default); on Windows it
  needs a signed-in user, as the user's PowerShell; elsewhere it is the user's shell as RustDesk's user;
* someone at the PC itself takes input back by moving its mouse; their keyboard use is not seen (a GUI's is);
* direct IP access has no RustDesk-layer encryption; the tailnet's WireGuard is what protects the session;
* screenshots come from the PC's own screenshot feature, so each costs a round trip of a full PNG.

## What an agent gets

* `desk/join(link)` — the human clicks **Share with agent** in the viewer, or **Invite a Rig agent** in a RigDesk PC's
  tray, and gives the agent the `rigdesk://<pc>/<grant>#<secret>` link. An invite lapses unclaimed after 15 minutes. Joining claims the PC's session for that agent alone; a
  link works once.
* **Standing grant.** rigdesk keeps who holds one, `"agent:<id>"` or `"graph:<name>"` per PC, in its own
  `grants` doc in Rig's store, and alone writes it: on the RigDesk page, which assigns any agent or every agent in a
  graph, or on the operator's Accept of a `desk/request`. It is not in Rig's settings. Such an agent needs no
  link: `desk/join(pc)` joins the PC (on a stock PC the plugin mints and claims on the bridge itself; a RigDesk PC is asked with `POST /join`). A desk call never joins a PC by
  itself, so a call cannot land on a PC the agent did not name; after its session ends, the agent joins again the same
  way. Stop and Block hold across a rejoin: they are on the agent, not its session, and only the human's unblock lifts
  them. An agent sharing through a link at the time is not
  displaced. A change applies at once and does not restart the bridge; taking a grant away ends a session held through
  it. A PC removed from settings loses its grants. A session held through the grant ends after
  5 minutes without a desk call, so other assigned agents can take the PC.
* **A session that ends** without the agent's own `desk/leave` (RigDesk restarts, the human ends the share or shares with
  another agent, an idle leave, the PC leaves Rig's settings, the operator unassigns it) sends the agent nothing: its next
  desk call is refused with why, until it joins again; Rig's log has it too. The human taking input, Stop and Block
  likewise send nothing: the PC's refusal of the next call says so. A change that lets the agent carry on is told at
  once, waking it: the human resuming it after Stop or Block, or handing input back. An agent whose desk call was
  refused while the person used the PC is told once, when they have been inactive for more than 5 s, as that refusal
  says; one never refused is not. While the PC is down, its MCP servers close for the holder and reopen when it is back.
* `desk/pcs` — every PC in Rig, with its client, whether it is up, whether it is assigned to the caller, and who holds
  it now.
* `desk/request(pc, why, kind)` — asks the operator, with Accept/Deny, about a stock PC: `join` (the default) joins
  the caller to it now for one session, as a share link would; `assign` gives it a standing grant. Refused at once for
  an unknown PC, or one already assigned to the caller.
  This ask, like `desk/connect`'s and an invite's, is the operator's alone (`Then.operator_only`): Rig offers it to no
  agent the caller's requests go to, here or on a linked machine, and refuses an agent's answer to it. Only the
  operator answers it, or the person at the PC through its own prompt.
  On a RigDesk PC, Accept has Rig's bearer ask the PC for the session (`POST /join`), with no share link.
  The PC admits it only while its own switch is on (`-AgentJoin`, and the PIN-locked pause), no other agent holds its
  session and the caller is not blocked there. The person at the PC is notified and can end the session from the tray.
  The PC's switch is read when the agent asks, and a closed one refuses at once with the PC's words, before the operator is asked.
  On a RigDesk PC the operator picks **Join once**, **Always allow** or **Deny**, whichever kind was asked. Join once is
  the Accept above. Always allow also gives the caller a standing grant to that PC, so its later `desk/request` or
  `desk/join(pc)` joins with no ask, through `POST /join` with the ask `standing grant` in the PC's journal. The PC's
  switch and another holder still refuse it. The RigDesk page lists the grant under the PC, and unassigning it there
  ends a session held through it; the agent's next desk call says so, and its next `desk/request` asks again.
  **The PC asks too.** While a join request waits for the operator, the PC itself shows "<agent> (Rig agent)" in its own
  accept prompt, where Rig is new enough to have plugins answer their own asks (`PluginHost.confirm_answered`). Its
  Accept answers the request as the operator's Accept (Join once) would, and its Dismiss as Deny; the agent is told the
  person at the PC answered. The first answer wins: when the operator answers first, the prompt is taken off the PC
  within 6 s, and an answer either side gives later changes nothing. On a stock PC, the operator's Accept takes the prompt
  away only once a RustDesk login has actually succeeded: Rig asks the bridge for one (`POST /login`), which tries the
  saved password once and does not dial it again on its own when the PC refuses it. If the PC refuses it, or no password
  is kept, the prompt stays up and the agent is told the operator accepted but it has not joined, so the person at the PC
  must Allow it there; their Allow then joins it over that connection, and their Dismiss, or a prompt that lapses, is told
  to it too. The agent is told it joined only after a login has succeeded. A stock PC whose rigdesk-bridge is too old to
  show requests (its `/health` has no `prompt: true`) is said in the operator's ask and on its row on the RigDesk page. A prompt the PC lets lapse (after 3 minutes) is shown again, three
  times in all. Either PC is sent `POST /offer {agent, ask, nonce}` over Rig's bearer; `POST /offer/end {ask}` takes
  the prompt away. A RigDesk PC shows the agent in its connection manager. A stock PC's rigdesk-bridge (a phone among
  them, as a notification with Allow) logs in to it with no password, so the PC shows RustDesk's own prompt, and on
  Allow that very connection carries the agent's session: no password is used, and a stock PC needs none kept in Rig
  (leave out `password_file`, and only the person's Allow lets an agent in). An allowed connection no agent claims within
  30 s, as when the operator answered first, is hung up. When the person closes a session there, allowed or logged in
  with the password, the agent's hold ends: its next desk call says the person at that PC ended it, and nothing dials
  the PC again, neither the saved password nor a desk call nor a viewer, until an agent joins it anew. An allowed
  connection that ends otherwise (ten idle minutes) ends the hold too with no password kept, and its next `desk/request`
  asks again; with one kept, the agent keeps its hold and its next action dials in with the password, as unattended
  access. How the answer is bound: it counts only when it comes on that PC's own `/events` stream under Rig's bearer,
  names that request and carries the 128-bit nonce Rig made for it, which goes to the PC alone and never to the agent;
  and only while no agent holds a session on that PC, since one could click Accept there. No prompt is shown while one does.
  RigDesk on Android takes passwords only, so it shows Allow only for a knock signed with Rig's pairing key over that connection's
  greeting and Rig's address, which the bridge makes with the key file named by `RIGDESK_PAIR_KEY_FILE`, read at each knock. A phone not paired refuses the knock, and the operator answers in Rig.
  **One tap on a phone.** A phone whose stock entry names `assistant` (its name in Rig Assistant, with `peer`) is asked
  by Rig Assistant instead: one notification, "<agent> — Rig agent of <operator_name>" (`operator_name` in the plugin's
  settings), with **Accept** and **Deny**, even while RigDesk's service is off. Accept turns on Input the first time only,
  then Android's own **Start now** for screen sharing, starts RigDesk's service, and once it listens tells Rig ready; Rig
  then sends the bridge `POST /offer` marked `accepted`, whose knock the phone admits with no second Allow, because its
  signed knock names the very ask the person accepted. Deny, or cancelling Start now, answers no; a phone that cannot start sharing
  says why in Rig's log, and the operator still answers. The notification goes when the request ends either way, the operator's answer included. Unanswered, it lapses
  after 3 minutes and is shown again, three times in all; after the last, the operator's ask is withdrawn and the agent
  told. With the phone's link to Rig down, the bridge's knock asks as above.
  A login there calling itself Rig with no proof is refused; with the right password it is an ordinary session, listed as "Remote session".
  Known limits:
  * a stock PC whose RustDesk approves by password only shows no Accept, so only the operator can answer;
  * on a stock PC, Accept fully authorizes the login that asked, so the person sees it connected at once, for up to 30 s if no agent then claims it;
  * an agent picks its own title, and the prompt shows it, marked "(Rig agent)": the name says who asks only as far as the title does;
  * a PC that hides its connection manager (`allow-hide-cm`) shows nothing;
  * a request open when Rig restarts is not shown on the PC again;
  * agents' shells run as Rig's own user, so an agent that can run commands on Rig's host can do what Rig can.
* `desk/join(pc)` — joins a PC assigned to the caller, by name. A desk call with no session joins the caller's
  assigned PC by itself only when it has exactly one; with more it is refused and lists them.
* `desk/<tool>` — the PC's own tools (screenshot, click, type, scroll, move, drag, key, shortcut, wait, clipboard
  and shell), the same on every PC, sent to the PC the calling agent joined. Images come back as PNG files under the
  plugin's state directory. `desk/shell(command, timeout_s)` answers `{exit_code, output, cut_bytes}`: output and
  errors as plain text, cut from the middle past 32 KiB; a command over its limit (60 s by default, 600 at most) is
  ended and refused as timed out, with what it printed. The PC's journal keeps each command and its status.
* `desk/attachment(id)` — an image the human sent with a message.
* `<pc>.<server>/<tool>` — the MCP servers already running on a RigDesk PC (Blender's, an IDE's), for the agent
  holding it alone. While an agent holds the PC, its RigDesk finds each MCP server listening on loopback; the plugin
  opens each under the holder's session (initialize, then tools/list) and tells the holder each one's tools by exact
  name, and when one goes. They load on request, for the holder alone: `tool_load` `<pc>.<server>/` lists their tools to
  it, any other agent is shown none, and a call by any but the holder is refused. A call goes through the PC under its holder and Block rules, as a desk call does, and is journaled there;
  a server that forgot its MCP session is opened again once. A call the server fails, or does not answer, is refused with its own
  error, and the page marks that server as not answering until a call succeeds. A PC's `mcp: false` in settings opens none, and turned off
  closes those open and tells the holder; the person at the PC has a switch of their own. A stock PC's bridge finds
  none by itself: it offers the servers its `stock.mcp_servers` name, each `{"url": "http://<host>[:port][/path]",
  "token_file": ...}` on the PC's own tailnet address (a phone's native tools, say), asked while an agent holds the PC
  and dropped when the address stops answering. The bridge sends the server its token; a client's never passes.
  A phone's native tools are not RigDesk's: Rig Assistant, a module in the same Android app, serves them to the agent
  resident on the phone through Rig's rig-assistant plugin, with its own setup and no screen sharing needed.
* `desk/connect(id, why)` with no password — needs no approval in Rig before dialing; the device asks its own person. A phone
  whose Rig Assistant hello says the ID gets one notification, and Rig files a card with Accept and Cancel. Any other device
  gets a plain knock: a stock RustDesk shows its own click-to-accept prompt, and the card offers Cancel alone, as Rig
  cannot answer that prompt. The first answer wins, and the other side is withdrawn. Rig's Accept knocks on the phone
  under Rig's signature, vouched accepted in Rig. The phone lets that knock in with no tap only while its screen sharing
  runs; with sharing off, Android lets only the person's tap start capture, so the notification stays up and the agent
  is told so. The knock goes to the phone's own tailnet address first, then to our PCs on the tailnet that answer, then
  to the ID server; a route that is not the device answers "Offline" and the next is tried. Each route gets a
  `rigdesk-bridge --once` with no password, which dials nothing until Rig knocks.
* `relay` picks the ID server a bare ID goes through after the tailnet, for both forms of `desk/connect`. `"private"`,
  the default, is our own: `connect_server`, else `id_server`. With neither set, a bare ID goes over the tailnet alone,
  and a device no route reaches is refused with a pointer to `"public"`. `"public"` is RustDesk's public server
  (`adhoc.PUBLIC_HOST`), used only when the agent asks for it. The card names every route, in order, so the operator
  sees a public server before anything is dialed through it. The tailnet routes come first either way.
  Trust: the tailnet vouches for a phone's hello, since only the tailnet reaches Rig Assistant's socket and only the
  operator's devices are on it. A false hello misplaces a notification and nothing more. The device dialed still checks
  that the login names its own ID, and a phone admits a knock vouched accepted only for an ask its own person accepted,
  or a knock vouched accepted in Rig only under Rig's pairing key, fetched from the `pair_key` route.
* `desk/connect(id, password, why)` — joins a PC by its RustDesk ID and password, with no prompt on the device. One of our RigDesk PCs that answers
  under that ID joins at once; any other PC is dialed only once the operator accepts, and its password waits in memory
  alone. The ask offers Join once, Always allow and Deny. Always allow keeps the password for that ID and lets that
  agent alone `desk/connect` to the ID again with no ask, with or without the password. The RigDesk page lists each such
  grant under **Always allowed**, and its **revoke** takes effect on the agent's next call. Unanswered for 15 minutes, the request lapses: it is withdrawn and the agent is told. `id` is the ID alone,
  `ID@host[:port]?key=<key>` for a self-hosted ID server, or `ID@<tailnet address>[:port]` to dial the PC directly, with
  no ID server. Only an address in 100.64.0.0/10 or a `*.ts.net` name is dialed so, and a name must resolve to tailnet
  addresses alone, as a direct session has no RustDesk encryption of its own and relies on the tailnet's. The PC needs
  direct IP access on, on port 21118 unless the address says otherwise, and must show that ID. Known limits:
  * a request open when Rig restarts stays open, as nothing that would withdraw it outlives the restart; its password
    is gone, so a later Accept refuses and dials nothing;
  * Accept dials through the relay the request named, on the ID server RigDesk's settings name at that moment: if
    `connect_server` or `id_server` changed after the request was filed, that is not the server the request named.
* `desk/join(link)` with a device's invite, `rigdesk://id.<RustDesk ID>/<grant>#<secret>` — the person at RigDesk on
  Android made it, and it needs no password. Rig dials the one tailnet address it knows is the device:
  the settings entry that is the device (see linking above), else the tailnet address the phone saying the link's ID
  gives in its Rig Assistant hello. The tailnet vouches for the node behind that address; a link can name any ID, and
  with neither nothing is dialed. No other PC and no ID server is contacted. While the invite's session lives, that entry cannot be joined by another agent, since the device names one. The device must first show it holds the invite: its greeting carries a tag
  keyed by the hash of the link's secret, over that connection's challenge and Rig's tailnet address. Without it, Rig sends nothing of the invite. The login then carries a signature by Rig's pairing key over the invite, that
  login's challenge and the agent Rig names. The device, which fetched the public half from the `pair_key` route, checks it, spends the invite on the
  first login that passes and confirms it with a second tag, without which Rig does not count the login as joined. So the first agent owns the session; the device shows that agent and can end it. The invite lapses
  after 15 minutes unclaimed. The person can instead make it for one agent, by its id on the device or from the agents
  that last used the PC in its tray; the device then refuses any other agent and the invite stays open. Known limits: a device requiring 2FA refuses invites, the session is the desktop only (no
  terminal), an invite spent on a login that then fails needs a new one, any tailnet peer that connects can see that an invite is open (not what it is), a join of the entry already waiting on the device's `/claim` when an invite starts is not refused, so both can then hold the device, and a wrong
  link between an ID and a device is the operator's to catch: Rig ties an ID to a device only by what the phone's hello or the entry says, and whoever holds the link and controls that address can make both tags.
  A device's invite asks no Accept in Rig and goes past Rig's PC assignment: any agent given the link may join, as a device has no agent shell to guard. The
  device keeps the first pairing key it fetches. If Rig later answers with a different one, the kept key stays until the person at the device accepts the new one, which
  revokes any open invite and is logged there; only then can the new Rig redeem its invites.
* `desk/leave` — ends the session.

## Agent shell and health (RigDesk PCs)

A Windows RigDesk PC installed with `-AgentShell on` runs commands from Rig with no desktop session: as SYSTEM in session 0,
where nothing it starts can draw on the user's screen, or as the signed-in user. The client signs the consent text in
the [RigDesk README](../../README.md#consent-text) first. **The PC's bearer token is then a SYSTEM credential:** keep
its `token_file` 0600 under `~/.rig/rigdesk`, let only Rig's host reach `tag:pc`, and rotate it by rerunning the
install line.

A Linux PC installed with `install-linux.sh` (agent shell on by default) runs commands as root, from its own transient
systemd unit with no display, or as the user signed in at its screen. Its agent shell is root's **management lane**,
apart from the desktop user's agent API, whose token that user can read: it takes its own token, the lane token, and
answers at `<url>/lane`. Keep it with `POST /x/rigdesk/token {pc, token, lane: true}` (it lands in
`~/.rig/rigdesk/<pc>.lane.token`, 0600) and name it as the PC's `lane_token_file`; `desk/shell`, the switch and what ran
then go to the lane. **The lane token is a root credential.** While the lane does not answer, the PC's shell reads as
closed (`lane_down`). The grant level stays `system` on the wire and reads "root" for a Linux PC.

* `desk/shell(pc, command, as, timeout_s)` runs one command on the named PC without joining it and without waiting on
  the person at it; `background: true` starts a job and answers its id at once, and `desk/shell(pc, job)` reads its
  state and output so far. A job outlives the call and Rig's restarts, a reboot ends it, and a PC runs at most 8.
  Without `pc` it runs on the PC the agent joined, as before.
* **Who may.** The operator allows an agent or every agent in a graph per PC on the RigDesk page, as the user or as
  SYSTEM (`POST /x/rigdesk/shell_grant {pc, grantee, level}`, `level: null` removes it); the grants live in the plugin's
  `grants` doc beside the stock-PC assignments. The agent holding the PC's desktop session may run commands as the
  user without a grant. Background jobs and job reads need SYSTEM. A tool policy denying `mcp:desk/shell` still refuses
  it, and the PC refuses on its own when its switch is off (`rigdesk.shell_off`), the person at it paused it
  (`rigdesk.shell_paused`), the human blocked that agent (`rigdesk.blocked`), it already runs 8 jobs
  (`rigdesk.jobs_full`) or the job is unknown (`rigdesk.no_job`); Rig refuses an agent with no grant
  (`rigdesk.shell_not_allowed`) or with a user grant asking for more (`rigdesk.system_not_granted`). `desk/pcs` tells
  each agent, per PC, what it may run there and whether the switch is on.
* **What ran.** The PC journals every command, run or refused, with agent, graph, as whom, exit code and duration; the
  PC's opened row on the RigDesk page lists the latest 25 (`GET /x/rigdesk/shell_ran?pc=`), and the PC's tray lists them
  for the person there.

The PC takes a health sample within a minute of boot and every 10 minutes after (raw figures only, never a verdict)
and keeps 24 h of them. Rig reads each new one when the PC says it on `/events`, and on every reconnect reads all it
missed, so a Rig restart or a network gap leaves no hole. It keeps 7 days per PC under `health/` in the plugin's state
directory and judges the newest against `plugins.rigdesk.health`:

    {"disk_free_warn_pct": 15, "disk_free_fault_pct": 5, "disk_wear_warn_pct": 80,
     "signature_warn_days": 3, "signature_fault_days": 7, "system_errors_warn": 25, "stale_after_min": 25}

Defender real-time protection off or an unhealthy drive is a fault; a drive's warning, a stopped automatic service that
failed, or a failed health script warns; an up PC with no sample for `stale_after_min` reads stale. The verdict is
`ok`, `warn`, `fault` or `stale` with the failing checks in words.

* Each change of a PC's verdict is published once as the event **`rigdesk.pc_health`** (subject: the PC; `state`,
  `was`, `failing`, `client`), so a routine can wake an agent on it. `rig status` prints a line for each PC in fault.
* `desk/pcs` gives each PC's `health: {state, failing}`; `desk/pcs(pc)` adds its newest sample in full.

What the human does reaches the owning agent as Rig messages (steered into its turn): taking input
back, Stop (which also interrupts its turn), handing it over, block and unblock, the session ending, and messages typed in the viewer with
their screenshots and clips. Each is keyed by the PC's boot and event id, so a reconnect never
delivers one twice; an image is copied before the PC is told it arrived.

The PC alone decides who may act: when the human holds input the PC refuses actions (reads still
work), and while blocked it refuses every call.

## Pages

* `/x/rigdesk/all` (the **RigDesk** tab): each PC, up or down and why, who holds input, the owning agent, and its MCP
  servers open for that agent (`mcp` in `GET /x/rigdesk/pcs`: Rig's switch, the PC's, why none, and each server's key,
  words, tools, and why its last call failed while it still fails). Opening a
  PC's row takes a screenshot when asked (`POST /x/rigdesk/screenshot {pc}`, through the PC's `/frame`; shown, kept
  nowhere, journaled on the PC; it works while the human has blocked the agent, since Block binds agents, not the operator) and, for a stock PC, assigns it to any agent or every agent in a graph, picked by title;
  each standing grant is listed by the agent's title with its unassign.
* A stock PC's row names the file its saved password is kept in, never the password, and a field replaces it
  (`POST /x/rigdesk/password {pc, password}`): the new one goes into that same file (0600), settings are unchanged, and
  its rigdesk-bridge restarts at once to log in with it. An agent holding the PC loses its session with the restart, and its
  next desk call says so. Use it when the row is down with "Wrong Password" because the
  PC's permanent RustDesk password changed. A RigDesk PC keeps no password: Rig reaches it with its token.
* A row among each owning agent's holds, beside its shell and sub-agents: its PC, the PC's state or who holds input, and how long it has been joined; the row opens RigDesk.
* An up PC's row shows its health verdict, free space per volume, RAM, CPU, Windows build and uptime; opened, the newest
  sample in full with each volume's week of free space as a line (`GET /x/rigdesk/health?pc=`), and its agent shell:
  the PC's switch, the allow list with a form to add to it, and what ran.
* `rig status` prints a line for each PC that is down, and for each in health fault.

## Testing off Windows

`cargo run -p rigdesk-agent --example fake_desk -- 39119 <token>` serves the same API over a stand-in
desktop and reads viewer commands (`mint`, `hand`, `human`, `block`, `unblock`, `msg <text>`, and for the agent shell
`shell on|off`, `pause on|off`, `sample`, `reboot`) from stdin. Its lane runs commands through `sh`; `FAKE_DESK_DIR` keeps its
journal, jobs and samples, `FAKE_DESK_HEALTH_S` sets the sampling interval and `FAKE_DESK_FIGURES` names a JSON file of figures.
Point a PC's `url` at `http://127.0.0.1:39119` on a scratch Rig.

# Deploying on Oracle Cloud (Always Free)

The bot runs on one free Oracle Cloud ARM server. Anyone who has the link and the login can call it from a
browser, the same way as `http://localhost:7860/client/` on your PC.

```
browser ──HTTPS──▶ Caddy (port 443: login + certificate for <ip>.sslip.io) ──▶ bot.py on 127.0.0.1:7860
browser ◀──UDP──▶ bot.py   (the call audio, WebRTC)
```

Why each piece is there:

- **Ampere A1, 4 cores and 24 GB (Always Free).** The bot needs about 1.5 GB of memory and real CPU,
  because hearing (Whisper "small") and the voice (Kokoro) run on the server. The free 1 GB machines are
  too small. Every library the bot uses has ARM builds; `setup.sh` was tested on emulated ARM Ubuntu 24.04.
- **HTTPS.** Browsers only allow the microphone on HTTPS pages. Caddy gets a free certificate for
  `<ip>.sslip.io`, a free name that points at the server's IP. This is the same idea as PakTaxFiler.
- **A login.** Each call uses your Gemini quota, so the page asks for a name and password first.
- **UDP open.** The call audio travels over UDP. The bot learns its public address from Google's free STUN
  server.
- **Only the Gemini key goes on the server.** Hearing and the voice run on the VM itself. Groq is only for
  testing, so its key stays on your PC.

## One-time: the Oracle account and the server (about 30 minutes)

1. **Sign up** at <https://www.oracle.com/cloud/free/>. Oracle asks for a card to check your identity. The
   Always Free resources are not charged. Do **not** upgrade to "Pay As You Go".
   - **Home region:** choose the one nearest to Pakistan, such as UAE East (Dubai) or India West (Mumbai).
     You cannot change it later, and Always Free servers only run in the home region.
2. **Create the server:** ☰ menu → Compute → Instances → **Create instance**.
   - Name: `order-agent`.
   - Image: **Canonical Ubuntu 24.04**. Use the normal image, not "Minimal".
   - Shape: Change shape → Ampere → **VM.Standard.A1.Flex**, 4 OCPUs and 24 GB memory.
   - Networking: create a new virtual cloud network and a public subnet, and keep "Assign a public IPv4
     address" on.
   - SSH keys: **Generate a key pair for me**, then **Save private key**. Keep that file safe; it is the
     only way into the server.
   - Click Create. Copy the **Public IP address** shown on the instance page.
   - If you see **"Out of capacity"**, try again later, or choose 2 OCPUs and 12 GB. That is enough for one
     call at a time.
3. **Open the ports in Oracle's firewall:** on the instance page, click the subnet → Security Lists →
   Default Security List → **Add Ingress Rules**. Add three rules, each with Source CIDR `0.0.0.0/0`:
   - IP Protocol TCP, destination port `80`
   - IP Protocol TCP, destination port `443`
   - IP Protocol UDP, destination port range `1024-65535`

## One-time: set up the bot on the server (about 15 minutes)

In PowerShell on your PC, with the key you saved (the path below is an example):

```powershell
# Windows refuses a private key other users can read: limit it to you, once
icacls "$HOME\Downloads\ssh-key.key" /inheritance:r /grant:r "$($env:USERNAME):R"
ssh -i "$HOME\Downloads\ssh-key.key" ubuntu@<public-ip>
```

Now you are on the server. Run:

```bash
curl -fsSLO https://raw.githubusercontent.com/Saifullah1999Pk/order-agent/main/deploy/oracle/setup.sh
bash setup.sh
```

The first run installs everything, then stops and asks for the Gemini key. Then:

```bash
nano ~/order-agent/.env        # paste one line: GOOGLE_API_KEY=your-key   then Ctrl+O, Enter, Ctrl+X
bash setup.sh                  # asks for a login name and password for the call page, then starts the bot
```

At the end it prints the call page link, `https://<ip-with-dashes>.sslip.io/client/`. Open the link, log
in, click Connect, and you are the restaurant.

## Everyday

| To | Run on the server |
|---|---|
| Watch the bot's log during a call | `journalctl -u order-agent -f` |
| Update to the latest `main` | `bash setup.sh` (pulls, installs, restarts; the login stays) |
| Change the login | `NEW_LOGIN=1 bash setup.sh` |
| Restart the bot | `sudo systemctl restart order-agent` |
| Read call reports | `ls ~/order-agent/reports/` |

## If something goes wrong

- **The page does not load.** Check the TCP 80/443 rules in step 3. Caddy needs port 80 to get the
  certificate; see `sudo journalctl -u caddy -n 50`.
- **The page loads but the call connects without sound, or never connects.** The UDP rule in step 3 is
  missing.
- **"Out of capacity" when creating the server.** Oracle has no free ARM machines in your region right now.
  Try again later, or with 2 OCPUs and 12 GB.
- **The bot says nothing.** Run `journalctl -u order-agent -n 100`. A Gemini quota error means the free
  daily quota is used up; it resets the next day.
- **The server disappeared after weeks of no use.** Oracle may take back Always Free servers that sit idle
  for days. Create it again with the steps above.

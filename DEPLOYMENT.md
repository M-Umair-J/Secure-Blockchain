# Deployment

Three ways to put Secure Blockchain online. Anyone with the link can watch and join with a phone. Only
someone with the operator password can start attacks or change settings.

## Your own server, with Docker Compose

Each bank runs in its own container, behind a web proxy that gets an HTTPS certificate by itself.
You need a Linux server with Docker, about 1 GB of memory, ports 80 and 443 open, and a domain that
points to it.

1. Copy the project to the server and create the settings file:

   ```
   cp .env.example .env
   ```

2. Fill in `.env`. Make each of the three secrets with:

   ```
   python3 -c "import secrets; print(secrets.token_urlsafe(24))"
   ```

3. Start it, then open `https://your-domain`:

   ```
   docker compose up -d --build
   ```

To try it without a domain, leave `DOMAIN=localhost` and open https://localhost. The browser warns
about the certificate, which is expected there.

| Task | Command |
|---|---|
| See what is running | `docker compose ps` |
| Read the logs | `docker compose logs -f dashboard` |
| Update after a change | `docker compose up -d --build` |
| Stop, keep the ledger | `docker compose down` |
| Delete the ledger and all wallets | `docker compose down --volumes` |

Back up the `secret` and `public` volumes together with the keystore password. Without all three,
the wallets cannot be recovered.

## GitHub Codespaces, for a presentation

The project runs on GitHub's computers for as long as you need it. This is the quickest way to get a
public link.

1. In the repository, choose **Code → Codespaces → Create codespace on main**.
2. Wait until the terminal shows the link and the operator password. The demo starts by itself.
3. If the terminal asks for it, open the **Ports** tab, right-click port 8100 and choose
   **Port Visibility → Public**.

The link ends in `trycloudflare.com`. It comes from a free Cloudflare quick tunnel and opens without any
warning page. Visitors use the link itself, and you log in as operator at the same link with `/room`.
The name is random and changes whenever the codespace has been stopped, so always show the QR code
from **Join by phone**. Cloudflare gives no uptime guarantee for these links. The terminal therefore also
prints GitHub's own link as a backup. There, visitors see a warning page first and choose **Continue**.

To start again after a break, open the same codespace. `bash start_online.sh --reset` begins a new ledger.

A codespace stops after 30 minutes without typing or terminal output. While the control room or a phone
has the site open, the demo prints a status line every 10 minutes, which counts. So keep the control room
open until you are done. After a stop, the link is a new one.

The codespace uses up your free monthly hours while it
runs. Stop it after use.

## Render, without a server

Everything runs in one container. Render may ask for a payment card, also for the free plan.

1. Push the project to a GitHub repository.
2. On [Render](https://render.com), choose **New → Blueprint** and select the repository. It reads
   `render.yaml` and generates the secrets.
3. When the service is live, find the operator password under **Environment** as
   `SECURE_BLOCKCHAIN_ADMIN_PASSWORD`.

A free service goes to sleep when nobody uses it and has no permanent disk. Open the link a few
minutes before you present, and expect a new ledger after each restart.

## Settings

| Variable | Meaning |
|---|---|
| `SECURE_BLOCKCHAIN_ADMIN_PASSWORD` | Operator login |
| `HTTP_PORT`, `HTTPS_PORT` | Ports Docker Compose opens, 80 and 443 by default. Automatic certificates need the defaults |
| `SECURE_BLOCKCHAIN_KEYSTORE_PASSWORD` | Encrypts the private keys on disk |
| `SECURE_BLOCKCHAIN_NETWORK_TOKEN` | How the banks recognise each other |
| `SECURE_BLOCKCHAIN_PUBLIC_URL` | Address shown in the QR code. With `https://` it also secures the login cookie |
| `SECURE_BLOCKCHAIN_TRUST_PROXY` | Set to `1` only behind a proxy, so that rate limits see the visitor's address |
| `SECURE_BLOCKCHAIN_DIFFICULTY` | Mining difficulty for a new ledger, 17 by default. Use 14 on slow processors |
| `SECURE_BLOCKCHAIN_DATA` | Data folder when everything runs in one process group |
| `PORT` | Port of the website, 8100 by default |

## On presentation day

- Run the demo on your laptop as the main plan and keep the online version as a backup, or the
  other way round. The heist needs no internet when it runs locally.
- Many university networks stop phones from reaching laptops. If `start_demo_phones.bat` does not
  work there, use the online version for the QR code, or a phone hotspot.
- The demo takes up to 300 phones. It was tested with 290 simulated ones on a laptop.
- Names that visitors choose appear on the screen. **Join by phone → Close joining** stops new ones.

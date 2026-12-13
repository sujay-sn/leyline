# n8n on the Google Cloud VM

Both n8n workflows (weekly meta and guide matching) run here, on an always-on
Compute Engine e2-micro, so their schedules fire whether or not the PC is on. The VM
holds no HoYoLAB cookies and nothing on it listens to the internet:

- n8n keeps its data in SQLite on a Docker volume, and publishes no ports.
- The editor is reached only through a Cloudflare Tunnel at `https://n8n.sujaysn.dev`,
  behind its own Cloudflare Access application, with n8n's own login as a second lock.
- SSH works only through Google's IAP range (`gcloud compute ssh ... --tunnel-through-iap`).
- The workflows send their results to the app (`genshin.projects.sujaysn.dev`) with the
  `leyline-n8n` Access service token. gplanner on the PC reads them from there.

The VM is rebuildable, not precious. The workflows live in git, the results live in R2,
and n8n's own data is just the owner account, the imported workflows and execution history.
The two env files are the only things worth keeping, so keep their values in your
password manager.

| File | What |
|---|---|
| `../docker-compose.vm.yml` | n8n (built from `../Dockerfile`) and `cloudflared` |
| `bootstrap.sh` | One-time setup: swap, Docker, log limits, security upgrades, the repo, blank env files |
| `n8n.env.example` | Becomes `/opt/leyline/env/n8n.env` |
| `tunnel.env.example` | Becomes `/opt/leyline/env/tunnel.env` |

All commands below run on the VM unless they say otherwise.

## First start

1. **SSH in** (from the PC):
   ```bash
   gcloud compute ssh leyline-vm --zone=us-east1-b --tunnel-through-iap
   ```
2. **Bootstrap** from a fresh copy of the script:
   ```bash
   curl -fsSLO https://raw.githubusercontent.com/sujay-sn/leyline/main/meta-n8n/vm/bootstrap.sh
   sudo bash bootstrap.sh
   ```
3. **Fill in the env files** (`sudo nano /opt/leyline/env/n8n.env`, then `tunnel.env`). Every
   value is new for the VM: a fresh `N8N_ENCRYPTION_KEY` (`openssl rand -hex 32`), the
   `leyline-n8n` service token, the upload and sync tokens, the LLM key and the tunnel token.
4. **Start it:**
   ```bash
   cd /opt/leyline/repo
   sudo docker compose -f meta-n8n/docker-compose.vm.yml up -d --build
   sudo docker compose -f meta-n8n/docker-compose.vm.yml ps
   ```
   n8n should be `healthy` within a minute or two, and `cloudflared` should log
   "Registered tunnel connection".

   If the build fails with `429 Too Many Requests` from `docker.n8n.io` (it rate-limits
   shared cloud IPs), pull the same official image from Docker Hub and tag it under the
   name the Dockerfile uses, then run the `up` command again:
   ```bash
   sudo docker pull n8nio/n8n:1.80.3
   sudo docker tag n8nio/n8n:1.80.3 docker.n8n.io/n8nio/n8n:1.80.3
   ```
5. **Open `https://n8n.sujaysn.dev`.** Sign in through Access, then create n8n's owner
   account.
6. **Import both workflows** into n8n:
   ```bash
   sudo docker compose -f meta-n8n/docker-compose.vm.yml exec n8n \
     n8n import:workflow --separate --input=/data/workflows
   ```
   No n8n credentials to set up: both workflows read their keys and tokens from
   `n8n.env` when they run.
7. **Bring over the guide-matching memory** (from the PC), so the first run reuses
   last run's LLM answers instead of asking again:
   ```bash
   gcloud compute scp meta-n8n/output/guides.json leyline-vm:/tmp/guides.json \
     --zone=us-east1-b --tunnel-through-iap
   ```
   then on the VM:
   ```bash
   sudo docker compose -f meta-n8n/docker-compose.vm.yml cp /tmp/guides.json n8n:/data/meta/guides.json
   rm /tmp/guides.json
   ```
8. **Run both workflows once by hand** from the editor, then activate them so their
   schedules take over.

## Update

After a merge to `main`:

```bash
cd /opt/leyline/repo
sudo git pull
sudo docker compose -f meta-n8n/docker-compose.vm.yml up -d --build
```

The image bakes in the workflow files, but n8n keeps the workflows it imported in its
database. When a workflow file changes, import it again (step 6) and check it in the editor.
The files carry no workflow ID, so a plain import adds a second copy: import over the
existing one by giving the file that workflow's ID, then turn it back on if it was active
(`n8n update:workflow --id=<id> --active=true`, then restart n8n).

## Sources that refuse Google Cloud

Some of the weekly meta's web sources challenge requests from Google Cloud addresses
(DESIGN.md section 15, question 19). Game8 serves Cloudflare, so its two pages come
through the app's source relay: keep `META_SOURCE_RELAY_URL` set in `n8n.env` (see
`n8n.env.example`). Prydwen challenges Cloudflare too, so the VM's runs go without its two
pages.

## The planner

The cookie-free planner (`gplanner plan --serve`) runs next to n8n, in the compose
file's `planner` profile (DESIGN.md, M11b phase 3 plan). It plans each run queued in the
app: Re-plan, a new collection from the PC, new meta or guides, and the cron after the
daily reset. It never holds the HoYoLAB cookies or a Notion token, and refuses to start
if either is in its env file.

1. In Cloudflare Zero Trust, create a service token named `leyline-planner`, add it to
   the app's Access policy for service tokens, and pin its client ID to `["planner"]` in
   `ACCESS_SERVICE_TOKENS` (`web/wrangler.jsonc`), then deploy the Worker.
2. On the VM, write `/opt/leyline/env/planner.env` from `vm/planner.env.example` (mode
   600, owned by root) with that token, `WEB_INGEST_TOKEN` and, if the Worker has one,
   `META_TOKEN`.
3. Start it:

   ```bash
   cd /opt/leyline/repo
   sudo docker compose -f meta-n8n/docker-compose.vm.yml --profile planner up -d --build planner
   sudo docker compose -f meta-n8n/docker-compose.vm.yml logs -f planner
   ```

   The log says `== planner serving`, then `== plan run ...` lines as runs come in.

After an update, add `--profile planner` to the `up` command above so the planner is
rebuilt too.

## Restarting the VM

Use `sudo reboot` on the VM. Avoid `gcloud compute instances reset`, which cuts the power:
anything written in the last few seconds can be lost, and a reset just after the bootstrap
left an empty clone and empty env files once. If that happens, remove `/opt/leyline/repo`
and `/opt/leyline/env` and run the bootstrap again.

## Logs and health

```bash
sudo docker compose -f meta-n8n/docker-compose.vm.yml logs -f n8n cloudflared
sudo docker stats --no-stream
free -m
```

After a weekly meta run, swap should be used lightly, not filled. If it fills, lower
`NODE_OPTIONS=--max-old-space-size=…` in `docker-compose.vm.yml`.

## Moving back to the PC

If the VM goes away, the PC's local setup still works as before:

1. On the PC: `docker compose -f meta-n8n/docker-compose.yml --env-file meta-n8n/.env up -d`,
   with the volumes kept from before the move.
2. In `meta-n8n/.env`, set `META_PUBLISH_MODE=both` and `GUIDES_PUBLISH_MODE=both`, so the
   app keeps getting fresh copies.
3. In the PC's root `.env`, leave `GUIDES_URL` and `META_URL` as they are (the app keeps
   serving the latest copies), or point them back at local files with `GUIDES_FILE` and
   `META_FILE`.

# Moving the public site from `dev_server.py` to nginx

Status: steps for the owner's review, 2026-12-25. **Nothing here has run on the Pi or in
Cloudflare.** Replaces steps 6–8 of the [December deploy plan](./2026-12-adr0031-deploy.md);
the design is [ADR-0031](../adr/0031-phase8-operations-basics.md) D4.

## What changes

| | Today (`dev_server.py`) | With nginx (`web`) |
|---|---|---|
| Site files on a repeat visit | 190 KB, downloaded again (`no-store`) | 6 KB (each file is checked, few are sent) |
| Too many requests from one visitor | No limit | Slowed, then a 429 |
| API down | Proxy error | A clear "try again shortly" answer |

The sizes are one map-page load in Chromium: today's from the live site, nginx's from the
rehearsal below. The API's own answers and speed do not change.

nginx runs next to the current server on another port. The public site moves only when the
owner changes the tunnel in step 2, and moving back is the same change in reverse.

## Checked beforehand

- **On the Pi, read only (2026-12-25):** the nginx config, its check script and both Compose files
  are identical to `main`, so **no backend deploy is needed first**. Port 8081 is free, the site's
  `pages/` files are there, no pipeline run is active, and the disk is 74% full.
- **Rehearsed on the laptop** with the same nginx image and config, the current site files and the
  API: `infra/nginx/check.sh` passed every check, and `/docs/bot` and `/legal` answered 200.
- **Not rehearsed:** the tunnel itself, visitors' addresses arriving through Cloudflare, and the
  Pi's arm64 image.

## Decide first: the drawn-area limit adds up to a second

The config allows one drawn-area request per second per visitor and holds the rest back. The map
page sends two at once (the summary and the dish list), so **the dish list waits about 1 second
on every new area**, and so does each further page of dishes. Measured with an API that answers
instantly:

| | Dish list, new area | Next page of dishes |
|---|---|---|
| Config today: `limit_req zone=area burst=5;` | 1.0 s | 1.0 s |
| With `limit_req zone=area burst=5 delay=2;` | under 0.01 s | first at once, then 1.0 s |

**Recommendation: add `delay=2` before the move.** The long-run rate, the refusal point (`burst=5`)
and the limit of two at once per visitor all stay. It is a one-line change to
`infra/nginx/firsthelios.conf` in its own PR, and that file must then reach the Pi with a backend
deploy before step 1. Without it, the move still works, but each new area feels slower than today.

## Before starting

- Not during a pipeline run. The next one starts 2027-01-10 18:00 UTC.
- On the Pi the login shell is fish, so type `bash` first. Then, once per session:

```bash
cd ~/First-Helios
DC=(docker compose -f infra/docker-compose.yml -f infra/docker-compose.pi.yml --env-file .env)
systemctl is-active helios-pipeline-loop          # "inactive" or "failed" is fine; "active" means stop
ls var/pipeline-host/AWAITING_SWAP                # must say: No such file
ss -ltn | grep ':8081 '                           # must print nothing
```

## Step 1. Start nginx beside the current server (Pi; owner or agent)

```bash
"${DC[@]}" pull web
"${DC[@]}" up -d --no-deps web                    # --no-deps leaves the API and database alone
sleep 35
bash infra/nginx/check.sh                         # must end: all checks passed
docker inspect helios-web-1 --format '{{.State.Health.Status}}'                     # healthy
docker inspect helios-web-1 --format '{{.HostConfig.RestartPolicy.Name}}'           # unless-stopped
```

Visitors still get the old server: `curl -sI https://firsthelios.com/ | grep -i cache-control`
says `no-store`.

**Undo:** `"${DC[@]}" stop web && "${DC[@]}" rm -f web`

## Step 2. Point the tunnel at nginx (Cloudflare dashboard; owner only)

Zero Trust → Networks → Tunnels → the tunnel → public hostnames (labels may have moved). Change
**both** `firsthelios.com` and `www.firsthelios.com` from `http://localhost:8080` to
`http://localhost:8081`. Leave any other hostname alone.

Check from any machine:

```bash
for h in firsthelios.com www.firsthelios.com; do
  curl -sI "https://$h/" | grep -iE '^(HTTP|cache-control|x-content-type-options)'
done                                              # 200, no-cache, nosniff; no-store = still the old server
for p in /healthz '/v1/venues?limit=1' /v1/price-index/cells /docs/bot /legal \
  /.well-known/http-message-signatures-directory; do
  curl -s -o /dev/null -w "%{http_code} $p\n" "https://firsthelios.com$p"
done                                              # all 200
```

Then on the Pi:

```bash
docker logs --since 5m helios-web-1 2>/dev/null | tail -5
```

**The first field must be visitors' own addresses, not all `172.…`.** If they are all `172.…`,
every visitor shares one rate limit: undo at once.

Last, in a browser: the map, a drawn area with its dish list, a restaurant, and a second load.

**Undo (seconds):** set both hostnames back to `http://localhost:8080`. The old server is still
running until step 3.

## Step 3. After a day, retire the old server (Pi; owner, needs `sudo`)

Look at the day's refusals first, leaving out `check.sh`'s own test addresses:

```bash
docker logs --since 24h helios-web-1 2>/dev/null | grep -v '^203\.0\.113\.' | grep -c '" 429 '
docker logs --since 24h helios-web-1 2>/dev/null | grep -v '^203\.0\.113\.' | grep -c '" 503 '
docker logs --since 24h helios-web-1 2>/dev/null | wc -l
```

If real visitors are getting 429s, stop here and look at the limits. Otherwise:

```bash
sudo systemctl disable --now helios-frontend
ss -ltn | grep ':8080 '                           # prints nothing
curl -s -o /dev/null -w '%{http_code}\n' https://firsthelios.com/   # 200
```

**Undo:** `sudo systemctl enable --now helios-frontend`, then step 2's undo.

## Afterwards

- **Site deploys do not change.** `helios-deploy-frontend` copies files into the folder nginx
  serves, and visitors get them on their next load.
- **A changed nginx config needs a new container:** `"${DC[@]}" up -d --no-deps --force-recreate
  web`. A reload keeps reading the old file.
- After step 3, `README.md` "Production (Pi)" and ADR-0031's status need a line saying nginx is live.

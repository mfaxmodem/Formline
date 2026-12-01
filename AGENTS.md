# Project rules

## Deployment workflow (mandatory)

Every change ships in two stages, in this order:

1. **Test first** — deploy the change to the test server `192.168.84.242` (`/opt/survey`, app on
   port `8090`) and verify it there: containers healthy, the touched flow works, logs clean.
2. **Then production, only after the owner approves** — deploy the very same commit to
   `new.zagroserp.ir`.

Never deploy untested code straight to production. A fix that must land in production is still
reproduced and verified on the test server first, unless the owner explicitly waives it.

## Servers

| | Test | Production |
|---|---|---|
| Host | `root@192.168.84.242` | `root@176.65.253.79` (ssh `-p 9011`) |
| Project | `/opt/survey` | `/opt/formline` |
| Compose | `docker-compose.yml` | `-f docker-compose.yml -f docker-compose.proxy.yml` |
| Entry | public `:8090` (nginx edge) | shared Caddy → `formline-edge:8080`, public https://new.zagroserp.ir |

Production shares the host with unrelated services. Changes there are limited to the
`/opt/formline` stack plus one site block in `/opt/stack/PakhshYar/deploy/Caddyfile`; back that
file up before editing, validate and reload Caddy instead of restarting it.

## Secrets

`.env` is never committed. It holds the database password, `SECRET_KEY`, `ADMIN_PASSWORD`,
gateway token and IPPanel credentials. Production has its own `.env` (copied from test, with
`BASE_URL=https://new.zagroserp.ir`); rotating `SECRET_KEY` or `ADMIN_PASSWORD` there is expected
when copying.

## Git

Default branch is `main`, remote `git@github.com:mfaxmodem/Formline.git`. Only the test server
holds a GitHub-authorized SSH key: to push from elsewhere, create a bundle, copy it to
`192.168.84.242`, push from a temporary clone there, then delete the bundle and clone.

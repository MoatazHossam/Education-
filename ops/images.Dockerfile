# Images the operations scripts (ops/midad.sh, ops/midad.ps1) run that the stack itself does not, pinned
# by digest so Dependabot (.github/dependabot.yml, directory /ops) proposes their updates (production
# finding S-15). Nothing builds this file: the scripts read the reference from the FROM line.
# (The scripts' PostgreSQL client and tool images come from docker-compose.yml and docker-compose.prod.yml.)
FROM rclone/rclone:1.76@sha256:62dae32d3bf7a5d665b6bdb184ae8a154f94a4ef3481de0172d9f25768166134

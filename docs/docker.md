# Run Northstar Commerce with Docker

Run these commands from the repository root with Docker running (Docker Desktop
on macOS). Build and run natively on Apple Silicon; no `--platform` option or
emulation is needed. Both upstream images support Linux ARM64 and AMD64.

```sh
docker build --pull -t northstar-commerce:local .
docker volume create northstar-commerce-data
docker run --detach --name northstar-commerce \
  --publish 127.0.0.1:8000:8000 \
  --mount type=volume,source=northstar-commerce-data,target=/data \
  northstar-commerce:local
```

Open <http://127.0.0.1:8000/docs>, or check the API:

```sh
curl --fail http://127.0.0.1:8000/orders
docker logs northstar-commerce
```

Uvicorn listens on `0.0.0.0:8000` inside the container; the published host port
is bound only to localhost. This existing synthetic orders API has no
authentication; keep the host binding local.

The runtime uses non-root UID/GID `10001:10001`. SQLite is configured through
the existing `NORTHSTAR_DATABASE_PATH` setting as
`/data/synthetic-orders.sqlite3`. Docker initializes a new named volume with the
image's writable `/data` ownership. The whole directory is mounted so SQLite
journal files persist alongside the database. The host's existing SQLite files
are excluded from the image and are not imported.

For the sales channel schema upgrade, stop the container and other writers
and take a consistent backup of the SQLite database on the volume. Starting
the upgraded image applies the migration before the API becomes ready. Keep
writers paused until the deployment and read smoke test are verified. The
old image cannot safely read the upgraded schema. If rollback is needed
before writes resume, restore the pre-upgrade backup and use the old image.
After writes resume, restoring that backup would discard the newer orders.
See the [sales channel specification](specs/sales-channel-tracking.md).

Stop and remove the container while keeping the database:

```sh
docker stop northstar-commerce
docker rm northstar-commerce
```

Run the same `docker run` command again to reuse the saved data. To remove all
local Docker resources created above, first stop and remove the container,
then run (the volume command permanently deletes its database):

```sh
docker volume rm northstar-commerce-data
docker image rm northstar-commerce:local
```

The build uses a pinned uv version and `uv sync --locked --no-dev` to enforce
`pyproject.toml`/`uv.lock` consistency and install only production dependencies.
It requires wheels (`--no-build`) and disables Python downloads, using the base
image's Python 3.13. Application source is copied directly and loaded through
`PYTHONPATH`; no project build or unlocked build dependencies are needed. uv and
its download cache are absent from the runtime image. Source and dependencies
remain owned by root; `/data` is writable by the runtime user for SQLite storage.

The Python base tag receives upstream patch/security updates, so builds lock
Python dependencies but are not bit-for-bit reproducible images. Rebuild with
`--pull` to pick up base updates. Building requires registry and package-index
access. Existing volumes must have permissions compatible with UID 10001;
replacing the named volume with a host bind mount requires preparing its
ownership separately.

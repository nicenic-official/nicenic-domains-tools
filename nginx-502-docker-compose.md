# Reproduce an Nginx 502 in Docker Compose with one text file

This lab creates one intentionally broken route. Both services run on the same Docker host. The app can pass a health check and serve a file through a published port while a request for that file through Nginx fails. The repair changes one line in the proxy configuration.

Use a disposable directory on a Linux Docker host with Docker Engine 28 or newer, a current Compose plugin, curl and local ports 8080 and 8081 free. Run the commands on the host using its local Docker context. Both published ports bind to IPv4 loopback. The Python file server is for this exercise only.

## Create the fixture

In a fresh directory, run the following commands. A unique response body makes the check more useful than a status code alone.

```sh
mkdir site conf.d
printf 'from-app\n' > site/probe.txt
```

Save the following as `compose.yaml`. The health check runs inside the app. It reads exactly the file we will later ask the proxy to fetch.

```yaml
services:
  app:
    image: python:3.13-alpine
    command: ["python", "-m", "http.server", "3000", "--bind", "0.0.0.0", "--directory", "/srv/www"]
    volumes:
      - ./site:/srv/www:ro
    ports:
      - "127.0.0.1:8080:3000"
    healthcheck:
      test:
        - CMD
        - python
        - -c
        - |
          import http.client
          c = http.client.HTTPConnection("127.0.0.1", 3000, timeout=2)
          c.request("GET", "/probe.txt")
          r = c.getresponse()
          raise SystemExit(0 if r.status == 200 and r.read().strip() == b"from-app" else 1)
      interval: 5s
      timeout: 3s
      retries: 10
  edge:
    image: nginx:alpine
    depends_on:
      app:
        condition: service_healthy
    volumes:
      - ./conf.d:/etc/nginx/conf.d:ro
    ports:
      - "127.0.0.1:8081:80"
```

Save this as `conf.d/default.conf`. The upstream is deliberately wrong. Keep the file in the mounted directory so that an editor replacing the file on save leaves the new version visible to Nginx.

```nginx
server {
    listen 80;
    location / {
        proxy_pass http://127.0.0.1:8080;
    }
}
```

## Establish the failing case

```sh
docker compose config -q
docker compose up -d --wait
docker compose ps
curl -sS -i http://127.0.0.1:8080/probe.txt
curl -sS -i http://127.0.0.1:8081/probe.txt
docker compose logs --tail=25 edge
```

Allow Nginx to start accepting connections before comparing results. The proxy has no health check, so Compose can report it running while its entrypoint is still starting.

| Origin | Destination | Expected before the change |
| --- | --- | --- |
| Inside app | 127.0.0.1:3000 | Healthy, matching file |
| Docker host | 127.0.0.1:8080 | HTTP 200, from-app |
| Docker host | 127.0.0.1:8081 | HTTP 502 |
| Inside edge | app:3000 | HTTP 200, from-app |

Check the fourth row from the same network namespace as the proxy.

```sh
docker compose exec -T edge busybox wget -O - http://app:3000/probe.txt
```

Look for a refused connection to `127.0.0.1:8080` in the Nginx error log. Inside `edge`, this points back to the proxy container, where nothing listens on 8080. Docker published 8080 on the host. The two services can use the [Compose service name and container port](https://docs.docker.com/compose/how-tos/networking/) directly.

## Change only the destination

Edit `conf.d/default.conf` on the host.

```diff
-        proxy_pass http://127.0.0.1:8080;
+        proxy_pass http://app:3000;
```

```sh
docker compose exec -T edge nginx -t &&
  docker compose exec -T edge nginx -s reload
```

Once the new workers take over, use the following check from the host. The status and body must both match. The subshell returns a nonzero exit status on a mismatch, which makes this suitable as a smoke test.

```sh
(
  set -eu
  result=$(curl -sS --max-time 5 -w '%{http_code}' http://127.0.0.1:8081/probe.txt)
  expected=$(printf 'from-app\n200')
  if [ "$result" != "$expected" ]; then
    printf '%s\n' 'Proxy check failed' >&2
    exit 1
  fi
  printf '%s\n' 'Proxy returned the expected file and HTTP 200'
)
```

For a useful control, temporarily restore the broken line in this lab, validate and reload. The smoke test should fail even as the app remains healthy. That result shows exactly which failure the test can catch.

## Clean up

Run `docker compose down` from this lab directory. The local text and configuration files remain for another run. If you adapt the test for a deployment, point it at the entry URL that callers actually use and choose a marker that identifies the intended release.

# Add an IPv4 and IPv6 release check to a web deployment

During a hosting cutover, both the new server and its predecessor may pass their health checks and present a valid certificate for the public hostname. If your deployment job requests `/health` once and accepts any 200, it can turn green even though visitors who connect to the former server are still running last week's release.

The check below gives the job a more useful acceptance condition by passing in the release label from the pipeline and requesting the same public file over both IPv4 and IPv6. For the job to succeed, each connection has to return HTTP 200 **and** the label associated with the release you just promoted.

## Decide what the file should mean

Generate the marker **as part of the build** and ship it with the files it describes. If an operator can upload a fresh `release.txt` to the former server independently of the application, the check can read the expected label there while the old code continues serving traffic. A public build number that changes with each release is sufficient, so there is no reason to expose usernames, secrets or filesystem paths in the file.

Choose its cache behavior according to what the job is supposed to verify. A small plain-text marker that reaches the origin can help check which deployment the edge selected, whereas a cached marker tells you what that edge was able to serve. If the acceptance criteria also cover a cached public page, give that page a separate check for a feature that belongs to the new release.

## Run the check

Save the script as `check-release.sh` and run it on a machine with direct IPv4 and IPv6 access and a trust store that recognizes the site's certificate. It expects a one-line label with at most one trailing newline. If the runner uses an outbound HTTPS proxy, establish where the destination connection originates before interpreting the family switch as evidence about the route to your site.

```bash
#!/usr/bin/env bash
set -u

if [[ $# -ne 2 || $1 != https://* || -z $2 ]]; then
  printf 'Usage: bash check-release.sh HTTPS_URL EXPECTED_LABEL\n' >&2
  exit 2
fi

url=$1
expected=$2
body_file=$(mktemp) || exit 2
trap 'rm -f "$body_file"' EXIT
failed=0

for family in 4 6; do
  if ! result=$(curl "-$family" -sS --max-time 10 -o "$body_file" \
      -w '%{http_code} %{remote_ip}' "$url"); then
    printf 'IPv%s: request failed\n' "$family" >&2
    failed=1
    continue
  fi

  read -r status peer <<< "$result"
  actual=$(cat "$body_file")
  if [[ $status == 200 && $actual == "$expected" ]]; then
    printf 'IPv%s %s HTTP %s: expected release\n' "$family" "$peer" "$status"
  else
    printf 'IPv%s %s HTTP %s: check status and release body\n' \
      "$family" "$peer" "$status" >&2
    failed=1
  fi
done

exit "$failed"
```

Replace the sample URL with your public endpoint for a manual run. In CI, take the expected marker from the release being deployed, because reading it from the public site immediately before the check would allow the former deployment to supply the very answer you'll accept.

```sh
bash check-release.sh https://www.example.test/release.txt 'release=42'
```

A successful run exits `0`. Either a failed request or an unexpected response yields `1`, while invalid arguments or an unavailable temporary file produce `2`. In the local TLS reproduction, IPv4 served `release=42` and IPv6 served `release=41`, so the check produced the following two lines even though both servers answered with HTTP 200.

```text
IPv4 127.0.0.1 HTTP 200: expected release
IPv6 ::1 HTTP 200: check status and release body
```

That run exited `1`, and when we changed the IPv6 listener to release 42, the same command exited `0`. Requesting a missing file also failed the check, which matters if a rewrite rule changes or the marker is moved. Since the script leaves redirects visible through their status code, use the final public release URL for this gate and check any expected redirect independently.

## What to do with a failed run

Start with the kind of failure the runner reported. An IPv6 connection error calls for checking the runner's connectivity, while a 200 carrying the old build gives you a peer address to compare with the deployment plan and the authoritative A and AAAA sets. In direct hosting, a peer that belongs to a retired target points to DNS, while a peer at the expected new address takes you to the virtual host and build serving the request. For a proxied site, follow the response through the CDN's delivery path.

Each invocation observes one selected peer per family, so when several addresses are published, test the provider-confirmed endpoints individually with `--resolve` before rerunning the check with ordinary resolution. Put that final run after the public cutover and before the job that retires the old environment. A red result then leaves both deployments available for diagnosis and tells the on-call engineer which route to inspect, instead of letting a green `/health` response quietly authorize the teardown.

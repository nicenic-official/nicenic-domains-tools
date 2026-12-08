# Inspect DKIM TXT record boundaries

This read-only check shows whether a long DKIM public value occupies one TXT record or several independent records. It needs Node.js and the lookup name from a message signed by the mail service you are checking.

## Input

Take the selector from s= and the signing domain from d= in the same DKIM-Signature. With s=mail and d=example.com, the query name is mail._domainkey.example.com. Replace those example values before running the commands. If the provider specifies a CNAME, use its instructions for the alias and examine the target for the key.

## Run

Save the following as inspect-dkim.cjs. The script prints DNS record boundaries and the byte lengths of the component strings. Its output contains no key material.

```js
const { resolveTxt } = require('node:dns').promises;

async function inspect(name) {
  const records = await resolveTxt(name);
  for (const [index, parts] of records.entries()) {
    const bytes = parts.map(part => Buffer.byteLength(part, 'utf8'));
    console.log({ record: index + 1, bytes, joinedBytes: bytes.reduce((a, b) => a + b, 0) });
  }
}
inspect(process.argv[2]).catch(error => {
  console.error(error.code || error.message);
  process.exitCode = 1;
});
```

```sh
node inspect-dkim.cjs mail._domainkey.example.com
```

## Interpret the result

One row with bytes [255, 155] means one TXT record contains two strings. In a local 410-byte ASCII test value, joining those strings without a separator recovered the original exactly. Two rows with [255] and [155] mean two separate records. Their order is immaterial and joining data across those rows would hide the configuration error. Those sample lengths illustrate one key and split point; other lengths are normal.

If there is one record, compare its complete joined value with the expected public record. A matching length is only a structural check. Once the values agree, send a new message and verify that the receiving system reports dkim=pass for the signature being tested. This final step exercises the signer and the receiver in addition to DNS.

[RFC 6376 §3.6.2.2](https://datatracker.ietf.org/doc/html/rfc6376#section-3.6.2.2)

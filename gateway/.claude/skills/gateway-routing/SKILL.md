---
name: gateway-routing
description: Change the Traefik gateway safely by adding a module router, keeping the middleware order that preserves problem+json errors, protecting the catch-all, keeping the api-docs router and merged OpenAPI document collision-free, keeping the Helm chart's copies in sync, and swapping the certificate for an enterprise CA.
---

# gateway-routing

Use when editing `gateway/traefik.yml`, `gateway/dynamic/*.yml`, `gateway/problem-responder/` or
`gateway/api-docs/`.

1. **Add a module router** in `dynamic/routers.yml`: a trailing-slash prefix rule, for example
   ``PathPrefix(`/api/v1/<module>/`)``, with `entryPoints: [websecure]`, `tls: {}`, the standard
   middleware list (step 3) and a `services` entry pointing at `http://<module>:8000`.
   - The trailing slash matters: `/api/v1/identity-evil/` must not match.
   - A path that needs a stricter limit (like `/api/v1/identity/auth/`) gets a longer-prefix
     router with the stricter limiter. Traefik prefers the longer rule.
   - So the new module's document joins the merge, add the module to `DC_API_DOCS_SERVICES` in
     two places: the `api-docs` service in `compose.yaml` (plus its `depends_on`) and
     `deploy/helm/contractum/templates/edge.yaml`. Add it to the `urls` list of
     `api-docs/swagger-initializer.js` too.
   - A module may own a second public prefix: contracts owns `/api/v1/glossary/` (router
     `glossary`). Such a router uses the same trailing-slash rule form, the same middleware list as
     the module's own router and the module's service. Declare the prefix in four places together:
     the router (and its Helm copy), `OWNED_PREFIXES` in `api-docs/merge.py`, the
     `EXTRA_PREFIX_ROUTERS` pin table in `tests/repo/test_gateway_config.py` and `extra_prefixes`
     in the module's route walker test. No `DC_API_DOCS_SERVICES` or `swagger-initializer.js`
     change: the module's own document carries both prefixes.
2. **Copy every changed file into the Helm chart.** The chart reads byte-identical copies:
   `deploy/helm/contractum/files/gateway/traefik.yml`, `files/gateway/dynamic/routers.yml`,
   `middlewares.yml`, `tls.yml` and `files/problem-responder/responder.py`.
   `tests/repo/test_helm_chart_sync.py` fails when a copy differs from its source, and when a
   `dynamic/*.yml` file other than `dev-mock-oidc.yml` is missing from the chart.
3. **The middleware order is fixed:** `[security-headers, cors, gateway-problems,
   strip-identity-headers, body-limit, <rate limiter>]`.
   - `security-headers` (HSTS) is outermost on every router, including `ui` and the catch-all, so
     HSTS also lands on the gateway's own 404, 413 and 429 problems. Never move it inward.
   - `cors` comes next, so CORS headers also land on re-rendered errors.
   - `gateway-problems` must stay outside (before) `body-limit` and the rate limiter, so it wraps
     them and sees their 413 and 429. That keeps every gateway error problem+json. Never move it
     inward or drop it from a router.
4. **The catch-all stays dumb.** `catchall-problem` (``PathPrefix(`/`)``, priority 1) targets only
   `problem-responder`, through `replace-path-404`. Never point it at an application service, and
   never give an application router a lower priority. The catch-all answers 404 on purpose for
   `/internal/...`, `/healthz`, `/readyz`, `/.well-known/...`, unknown modules and sanitized
   dot-segment paths.
5. **Thresholds** live only in `dynamic/middlewares.yml`, as integers (`body-limit`
   `maxRequestBodyBytes`, `rateLimit` average, period and burst). Update the constants at the top
   of `tests/e2e/test_gateway.py` when you change one.
6. **No authentication here.** Services verify tokens themselves. Never add a forward-auth or
   basic-auth middleware as the only control. `strip-identity-headers` only removes spoofable
   identity headers.
7. **Swap the certificate for an enterprise CA.** `dynamic/tls.yml` reads `/run/secrets/tls.crt`
   and `/run/secrets/tls.key`, so no configuration change is needed.
   - Helm (the deployment): put the certificate chain and key into the `kubernetes.io/tls` Secret
     named by `secrets.gatewayTls` in `values.yaml` (default `dc-gateway-tls`). The gateway pod
     mounts it at `/run/secrets`. `docs/admin/deploy-kubernetes.md` also covers cert-manager.
   - Compose (the local stack): the `traefik` container mounts the `traefik` subpath of the
     `dev-secrets` volume at `/run/secrets`; replace the two files there.
   - Keep `options.default.minVersion: VersionTLS12`. Clients then trust your CA instead of
     `.dev/ca.crt`.
8. **There are exactly two non-module routers: `api-docs` and `ui`.** Do not add another.
   - `api-docs`: rule ``Path(`/api/v1/openapi.json`) || Path(`/api/v1/docs`) ||
     PathPrefix(`/api/v1/docs/`)``, the standard middleware list, service `http://api-docs:8080`.
     The exact `Path`s plus the trailing-slash prefix keep `/api/v1/docsevil` on the catch-all.
     Under `/api/v1/docs/` the server serves only its allow-list of vendored Swagger files; never
     load a script, style, validator or spec from another origin (CSP `default-src 'self'`,
     `validatorUrl: "none"`).
   - `ui`: rule ``(Method(`GET`) || Method(`HEAD`)) && PathPrefix(`/`) && !PathPrefix(`/api/`) &&
     !Path(`/api`) && !PathPrefix(`/internal/`) && !PathPrefix(`/.well-known/`) &&
     !Path(`/healthz`) && !Path(`/readyz`)``, priority 2, middlewares
     `[security-headers, gateway-problems, rl-ui]` (no `cors`: same origin; no body limit: GET and
     HEAD carry no body), service `http://ui:8080`. The UI's CSP and other headers come from
     nginx in the `ui` container, not from here.
   - Both rules are pinned exactly in `tests/repo/test_gateway_config.py`; change rule and pin
     together. A new reserved path needs an exclusion in the `ui` rule and its pin, plus a test
     in `tests/e2e/test_gateway.py` that the path still answers the catch-all 404.
9. **Merge collisions are fixed in the service, never in the merge.** `api-docs/merge.py` keeps a
   component with the same name and canonically identical JSON once (the shared `Problem` and
   `bearerAuth`). It refuses, naming both owners: the same name with different content, a
   duplicate `operationId`, a duplicate path, a path outside the owner's `/api/v1/<svc>/`
   prefix and its `OWNED_PREFIXES` entries, and a path under another service's owned prefix. `tests/repo/test_openapi_merge.py` runs the same merge over the four in-process apps,
   so a collision fails CI; on a running stack `api-docs` stays unhealthy and serves no document.
   Rename the model (module-unique names such as `IdentityUserOut`) or the operation in the
   service. Never add renaming, prefixing or "last one wins" to the merge.
10. **Upgrade Swagger UI** by changing the version and the `ADD --checksum=sha256:` value in
    `infra/docker/api-docs.Dockerfile` (the sha256 of the npm tarball; check its sha512 against
    npm's `dist.integrity`), after a package legitimacy check. Keep the `tar` unpack. Never use
    `npm install`, which would run the package's install script.
11. **The dev-only mock IdP route** lives alone in `dynamic/dev-mock-oidc.yml` (header comment
    `DEV ONLY`, router `mock-oidc-dev`, ``PathPrefix(`/entra/`)``, `security-headers` only, no
    stripPrefix). The mock derives `iss` from `Host`, `X-Forwarded-Proto` and the path, so
    stripping would change the issuer. Never add `mock-oidc` or `fake-graph` to any other gateway
    file; `tests/repo/test_compose_topology.py` pins that and the shape of the file. The Helm
    chart never ships this file.
12. **Verify** with `uv run pytest -m unit tests/repo/test_gateway_config.py
    tests/repo/test_problem_responder.py tests/repo/test_openapi_merge.py
    tests/repo/test_helm_chart_sync.py`, then `bash scripts/e2e.sh tests/e2e/test_gateway.py`.
    Traefik watches the dynamic directory, but restart the container after a change to
    `traefik.yml`.

/**
 * x402-meter Cloudflare Worker Gateway
 * Implements x402 v2 HTTP 402 Payment Required edge metering with live facilitator discovery.
 */

const DEFAULT_FACILITATOR = "https://x402.org/facilitator";
const DEFAULT_NETWORK = "eip155:84532";
const DEFAULT_ASSET = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"; // Base Sepolia USDC
const DEFAULT_PAY_TO = "0x000000000000000000000000000000000000dEaD";

const ROUTES = {
  "/v1/audit": { usd: "0.02", atomic: "20000", description: "Metered lockfile security & supply-chain audit" },
  "/v1/verify": { usd: "0.01", atomic: "10000", description: "Metered reproducible verification certificate" },
};

function encodeBase64Json(obj) {
  const json = JSON.stringify(obj);
  const bytes = new TextEncoder().encode(json);
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin);
}

function buildPaymentRequired(resourceUrl, routeCfg, payTo) {
  return {
    x402Version: 2,
    error: "PAYMENT-SIGNATURE header is required",
    resource: {
      url: resourceUrl,
      description: routeCfg.description,
      mimeType: "application/json",
    },
    accepts: [
      {
        scheme: "exact",
        network: DEFAULT_NETWORK,
        amount: routeCfg.atomic,
        asset: DEFAULT_ASSET,
        payTo,
        maxTimeoutSeconds: 60,
        extra: { name: "USDC", version: "2" },
      },
    ],
  };
}

function jsonResponse(body, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(body, null, 2), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "access-control-allow-origin": "*",
      ...extraHeaders,
    },
  });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const payTo = (env && env.X402_PAY_TO) || DEFAULT_PAY_TO;
    const facilitator = (env && env.X402_FACILITATOR_URL) || DEFAULT_FACILITATOR;

    if (request.method === "OPTIONS") {
      return new Response(null, {
        status: 204,
        headers: {
          "access-control-allow-origin": "*",
          "access-control-allow-methods": "GET, POST, OPTIONS",
          "access-control-allow-headers": "Content-Type, PAYMENT-SIGNATURE, X-PAYMENT",
        },
      });
    }

    if (url.pathname === "/" || url.pathname === "/health") {
      return jsonResponse({
        service: "x402-meter-gateway",
        x402Version: 2,
        network: DEFAULT_NETWORK,
        facilitator,
        endpoints: ["/health", "/pricing", "/facilitator/supported", "/v1/audit", "/v1/verify"],
      });
    }

    if (url.pathname === "/pricing") {
      return jsonResponse({
        x402Version: 2,
        network: DEFAULT_NETWORK,
        asset: DEFAULT_ASSET,
        payTo,
        routes: ROUTES,
      });
    }

    if (url.pathname === "/facilitator/supported") {
      try {
        const res = await fetch(`${facilitator}/supported`, {
          headers: { accept: "application/json" },
        });
        const data = await res.json();
        return jsonResponse({ facilitator, status: res.status, supported: data }, res.status);
      } catch (err) {
        return jsonResponse({ error: "facilitator_unreachable", detail: String(err) }, 502);
      }
    }

    const routeCfg = ROUTES[url.pathname];
    if (routeCfg) {
      const paymentSig = request.headers.get("PAYMENT-SIGNATURE") || request.headers.get("X-PAYMENT");
      const requirement = buildPaymentRequired(url.toString(), routeCfg, payTo);

      if (!paymentSig) {
        return jsonResponse(
          {
            error: "Payment Required",
            x402Version: 2,
            price_usd: routeCfg.usd,
            accepts: requirement.accepts,
          },
          402,
          { "PAYMENT-REQUIRED": encodeBase64Json(requirement) }
        );
      }

      // Verify payment signature against live x402 facilitator
      try {
        const verifyRes = await fetch(`${facilitator}/verify`, {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({
            x402Version: 2,
            paymentHeader: paymentSig,
            paymentRequirements: requirement.accepts[0],
          }),
        });
        const verifyData = await verifyRes.json();
        if (!verifyRes.ok || !verifyData.isValid) {
          return jsonResponse(
            { error: "Invalid payment signature", facilitator_response: verifyData },
            402,
            { "PAYMENT-REQUIRED": encodeBase64Json(requirement) }
          );
        }
        return jsonResponse({
          ok: true,
          route: url.pathname,
          settled_via: facilitator,
          verification: verifyData,
          result: { status: "metered_access_granted", price_usd: routeCfg.usd },
        });
      } catch (err) {
        return jsonResponse({ error: "facilitator_verify_failed", detail: String(err) }, 502);
      }
    }

    return jsonResponse({ error: "Not Found", endpoints: ["/health", "/pricing", "/v1/audit", "/v1/verify"] }, 404);
  },
};

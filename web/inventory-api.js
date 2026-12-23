import { PublicClientApplication } from "https://esm.sh/@azure/msal-browser@3";

// Replace these placeholders with your Entra External ID & Container App values
const API_BASE = "https://<your-api-fqdn>";
const API_SCOPE = "api://<API_CLIENT_ID>/access_as_user";

const msalConfig = {
  auth: {
    clientId: "<SPA_CLIENT_ID>",
    authority: "https://<tenant>.ciamlogin.com/<tenant_id>",
    redirectUri: window.location.origin,
  },
  cache: {
    cacheLocation: "sessionStorage",
  },
};

const msal = new PublicClientApplication(msalConfig);
let msalReady = null;

async function ensureMsal() {
  if (!msalReady) {
    msalReady = (async () => {
      await msal.initialize();
      await msal.handleRedirectPromise();
    })();
  }
  return msalReady;
}

export async function signIn() {
  await ensureMsal();
  await msal.loginRedirect({ scopes: [API_SCOPE] });
}

export async function signOut() {
  await ensureMsal();
  const account = msal.getAllAccounts()[0];
  await msal.logoutRedirect({ account });
}

export async function getActiveAccount() {
  await ensureMsal();
  return msal.getAllAccounts()[0] || null;
}

export async function getAccessToken({ interactive = false } = {}) {
  await ensureMsal();
  const accounts = msal.getAllAccounts();
  if (!accounts.length) {
    if (interactive) {
      await msal.loginRedirect({ scopes: [API_SCOPE] });
    }
    return null;
  }

  try {
    const res = await msal.acquireTokenSilent({
      scopes: [API_SCOPE],
      account: accounts[0],
    });
    return res.accessToken;
  } catch {
    if (interactive) {
      await msal.acquireTokenRedirect({ scopes: [API_SCOPE] });
    }
    return null;
  }
}

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function apiRequest(path, { method = "GET", body, idempotencyKey } = {}) {
  const token = await getAccessToken({ interactive: false });
  if (!token) {
    throw new ApiError(401, "AUTH_REQUIRED");
  }

  const headers = { Authorization: `Bearer ${token}` };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (idempotencyKey) headers["Idempotency-Key"] = idempotencyKey;

  const res = await fetch(`${API_BASE}${path}`, {
    method,
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });

  if (!res.ok) {
    const errBody = await res.json().catch(() => ({}));
    throw new ApiError(res.status, errBody.detail || `API error ${res.status}`);
  }

  if (res.status === 204) return null;
  return res.json();
}

export const InventoryAPI = {
  list(params = "") {
    return apiRequest(`/api/inventory${params}`);
  },
  create(item, idempotencyKey = crypto.randomUUID()) {
    return apiRequest("/api/inventory", { method: "POST", body: item, idempotencyKey });
  },
  update(id, patch, idempotencyKey = crypto.randomUUID()) {
    return apiRequest(`/api/inventory/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: patch,
      idempotencyKey,
    });
  },
  adjust(id, delta, idempotencyKey = crypto.randomUUID()) {
    return apiRequest(`/api/inventory/${encodeURIComponent(id)}/adjust`, {
      method: "POST",
      body: { delta },
      idempotencyKey,
    });
  },
  remove(id, idempotencyKey = crypto.randomUUID()) {
    return apiRequest(`/api/inventory/${encodeURIComponent(id)}`, {
      method: "DELETE",
      idempotencyKey,
    });
  },
};

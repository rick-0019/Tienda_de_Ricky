/**
 * Portero Seguro (Cloudflare Worker) para Cero Comisión
 * -------------------------------------------------------
 * Este Worker recibe las publicaciones de los Kits de Vendedores,
 * verifica su clave personal (HMAC) y que estén activos en vendedores.json,
 * valida límites de seguridad y escribe ÚNICAMENTE en su propia carpeta
 * dentro del repo auxiliar `vendedores-tienda`.
 *
 * Variables de entorno / Secretos en Cloudflare:
 * - GITHUB_TOKEN   (Secret): Fine-grained token solo para `vendedores-tienda` (Contents: Read & Write)
 * - MASTER_SECRET  (Secret): Clave maestra idéntica a la guardada en tu panel admin local
 * - GITHUB_OWNER   (Texto, opcional): "rick-0019"
 * - VENDORS_REPO   (Texto, opcional): "vendedores-tienda"
 * - STORE_REPO     (Texto, opcional): "Tienda_de_Ricky"
 * - GITHUB_BRANCH  (Texto, opcional): "main"
 */

const DEFAULT_MAX_PRODUCTS = 15;
const HARD_MAX_PRODUCTS = 200;
const MAX_IMAGES_PER_PRODUCT = 6;
const MAX_IMAGE_BYTES = 1.5 * 1024 * 1024; // 1.5 MB máx por imagen optimizada

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
      "Access-Control-Allow-Headers": "Content-Type, X-Vendor-Id, X-Vendor-Key, X-Admin-Secret",
    },
  });
}

async function computeExpectedKey(masterSecret, vendorId, keyVersion = 1) {
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey(
    "raw",
    enc.encode(masterSecret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"]
  );
  const sig = await crypto.subtle.sign("HMAC", key, enc.encode(`${vendorId}:${keyVersion}`));
  const hex = Array.from(new Uint8Array(sig))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
  return `vdr_${keyVersion}_${hex.slice(0, 32)}`;
}

function timingSafeEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) {
    diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  }
  return diff === 0;
}

function isSafeVendorId(vid) {
  return typeof vid === "string" && /^[a-z0-9][a-z0-9-]{0,40}$/.test(vid);
}

function isSafeImageFilename(name) {
  return (
    typeof name === "string" &&
    /^[a-zA-Z0-9._-]{1,120}\.(webp|jpg|jpeg|png)$/i.test(name) &&
    !name.includes("..")
  );
}

async function fetchActiveVendor(env, vendorId) {
  const owner = (env.GITHUB_OWNER || "rick-0019").trim();
  const storeRepo = (env.STORE_REPO || "Tienda_de_Ricky").trim();
  const branch = (env.GITHUB_BRANCH || "main").trim();
  const url = `https://raw.githubusercontent.com/${owner}/${storeRepo}/${branch}/vendedores.json?t=${Date.now()}`;

  const res = await fetch(url, {
    headers: { "User-Agent": "CeroComisionPortero/1.0" },
    cf: { cacheTtl: 0 },
  });
  if (!res.ok) {
    throw new Error(`No se pudo consultar vendedores.json (HTTP ${res.status})`);
  }
  const list = await res.json();
  if (!Array.isArray(list)) return null;
  return list.find((v) => v && v.id === vendorId) || null;
}

async function verifyVendorAuth(request, env) {
  if (!env.MASTER_SECRET || !env.GITHUB_TOKEN) {
    return { error: "El servidor no tiene configurados MASTER_SECRET o GITHUB_TOKEN.", status: 500 };
  }

  const vendorId = (request.headers.get("X-Vendor-Id") || "").trim().toLowerCase();
  const vendorKey = (request.headers.get("X-Vendor-Key") || "").trim();

  if (!isSafeVendorId(vendorId) || !vendorKey) {
    return { error: "Credenciales de vendedor inválidas.", status: 401 };
  }

  const vendor = await fetchActiveVendor(env, vendorId);
  if (!vendor || vendor.esPrincipal) {
    return { error: "Vendedor no registrado en la tienda.", status: 403 };
  }
  if (vendor.activo === false) {
    return { error: "Tu cuenta de vendedor está pausada. Consultá con el administrador.", status: 403 };
  }

  const keyVersion = Number(vendor.key_version || 1);
  const expectedKey = await computeExpectedKey(env.MASTER_SECRET, vendorId, keyVersion);
  if (!timingSafeEqual(vendorKey, expectedKey)) {
    return { error: "Clave de vendedor incorrecta o revocada. Consultá con el administrador.", status: 403 };
  }

  return { vendorId, vendor };
}

async function githubRequest(env, method, path, payload = null, query = "") {
  const owner = (env.GITHUB_OWNER || "rick-0019").trim();
  const repo = (env.VENDORS_REPO || "vendedores-tienda").trim();
  const encodedPath = path.split("/").map(encodeURIComponent).join("/");
  const url = `https://api.github.com/repos/${owner}/${repo}/contents/${encodedPath}${query}`;

  const headers = {
    Authorization: `Bearer ${env.GITHUB_TOKEN}`,
    Accept: "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "CeroComisionPortero/1.0",
  };
  const init = { method, headers };
  if (payload !== null) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(payload);
  }
  return fetch(url, init);
}

async function githubGetMeta(env, path) {
  const branch = (env.GITHUB_BRANCH || "main").trim();
  const res = await githubRequest(env, "GET", path, null, `?ref=${encodeURIComponent(branch)}`);
  if (res.status === 404) return null;
  if (!res.ok) throw new Error(`GitHub GET error ${res.status}`);
  return res.json();
}

async function githubPutBase64(env, path, contentBase64, commitMsg, skipSameSizeBytes = null) {
  const branch = (env.GITHUB_BRANCH || "main").trim();
  const existing = await githubGetMeta(env, path);
  if (skipSameSizeBytes !== null && existing && existing.size === skipSameSizeBytes) {
    return false;
  }
  const payload = {
    message: commitMsg,
    content: contentBase64,
    branch,
  };
  if (existing && existing.sha) {
    payload.sha = existing.sha;
  }
  const res = await githubRequest(env, "PUT", path, payload);
  if (!res.ok) {
    const errText = await res.text().catch(() => "");
    throw new Error(`GitHub PUT error ${res.status}: ${errText.slice(0, 160)}`);
  }
  return true;
}

function utf8ToBase64(str) {
  const bytes = new TextEncoder().encode(str);
  let binary = "";
  for (let i = 0; i < bytes.length; i++) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary);
}

function base64ToUtf8(b64) {
  const clean = b64.replace(/\s/g, "");
  const binary = atob(clean);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  return new TextDecoder().decode(bytes);
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function formatPriceSimple(priceStr) {
  const raw = String(priceStr || "").trim();
  if (!raw) return "";
  const digits = raw.replace(/[^\d]/g, "");
  if (digits && /^[\$\s\d.,]+$/.test(raw)) {
    return "$ " + Number(digits).toLocaleString("es-AR");
  }
  return raw;
}

async function handleProductPreview(env, globalId, requestUrl) {
  const owner = (env.GITHUB_OWNER || "rick-0019").trim();
  const storeRepo = (env.STORE_REPO || "Tienda_de_Ricky").trim();
  const branch = (env.GITHUB_BRANCH || "main").trim();
  const storePublicBase = (env.STORE_PUBLIC_URL || "https://cerocomision.ar/").trim();
  const targetRedirect = `${storePublicBase}?p=${encodeURIComponent(globalId)}`;

  let title = "Cero Comisión - Vidriera Abierta";
  let description = "Vidriera abierta de trato directo entre personas. Vos publicás, arreglás por WhatsApp y te quedás con el 100% de tu venta.";
  let imageUrl = "";

  try {
    const vUrl = `https://raw.githubusercontent.com/${owner}/${storeRepo}/${branch}/vendedores.json?t=${Date.now()}`;
    const vRes = await fetch(vUrl, { headers: { "User-Agent": "CeroComisionPortero/1.0" }, cf: { cacheTtl: 30 } });
    const vendors = vRes.ok ? await vRes.json() : [];

    let matchedVendor = null;
    let rawProdId = globalId;

    for (const v of vendors) {
      if (!v || v.activo === false) continue;
      if (!v.esPrincipal && globalId.startsWith(`${v.id}-`)) {
        matchedVendor = v;
        rawProdId = globalId.slice(v.id.length + 1);
        break;
      }
    }
    if (!matchedVendor) {
      matchedVendor = vendors.find((v) => v && v.esPrincipal) || {
        id: "ricky",
        nombre: "Ricky",
        baseUrl: "./",
        esPrincipal: true,
      };
    }

    const baseUrl =
      !matchedVendor.baseUrl || matchedVendor.baseUrl === "./"
        ? storePublicBase
        : matchedVendor.baseUrl.endsWith("/")
          ? matchedVendor.baseUrl
          : `${matchedVendor.baseUrl}/`;

    const pRes = await fetch(`${baseUrl}productos.json?t=${Date.now()}`, {
      headers: { "User-Agent": "CeroComisionPortero/1.0" },
      cf: { cacheTtl: 30 },
    });
    if (pRes.ok) {
      const prods = await pRes.json();
      const prod = (prods || []).find((p) => String(p.id) === String(rawProdId));
      if (prod) {
        const priceTxt = formatPriceSimple(prod.precio);
        title = priceTxt ? `${prod.titulo} (${priceTxt}) | Cero Comisión` : `${prod.titulo} | Cero Comisión`;
        const parts = [];
        if (prod.condicion) parts.push(prod.condicion);
        if (prod.descripcion) parts.push(prod.descripcion);
        if (matchedVendor.nombre) parts.push(`Vendido por ${matchedVendor.nombre}`);
        description = parts.join(" · ") || description;

        const firstImg = Array.isArray(prod.imagenes) && prod.imagenes[0] ? prod.imagenes[0] : "";
        if (firstImg) {
          imageUrl = /^https?:\/\//i.test(firstImg)
            ? firstImg
            : `${baseUrl}imagenes/${encodeURIComponent(firstImg).replace(/%2F/g, "/")}`;
        }
      }
    }
  } catch (e) {
    // Fallback al título genérico si algo falla
  }

  const html = `<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <title>${escapeHtml(title)}</title>
  <meta property="og:type" content="product">
  <meta property="og:site_name" content="Cero Comisión">
  <meta property="og:title" content="${escapeHtml(title)}">
  <meta property="og:description" content="${escapeHtml(description)}">
  ${imageUrl ? `<meta property="og:image" content="${escapeHtml(imageUrl)}">` : ""}
  <meta property="og:url" content="${escapeHtml(requestUrl)}">
  <meta name="twitter:card" content="summary_large_image">
  <meta http-equiv="refresh" content="0;url=${escapeHtml(targetRedirect)}">
</head>
<body style="background:#0d0d0d;color:#e0e0e0;font-family:sans-serif;text-align:center;padding:40px;">
  <p>Abriendo producto...</p>
  <p><a href="${escapeHtml(targetRedirect)}" style="color:#00e5ff;">Hacé clic acá si no redirige automáticamente</a></p>
  <script>window.location.replace(${JSON.stringify(targetRedirect)});</script>
</body>
</html>`;

  return new Response(html, {
    status: 200,
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "public, max-age=60",
    },
  });
}

function getArgentinaDateStr() {
  const now = new Date(Date.now() - 3 * 60 * 60 * 1000);
  return now.toISOString().slice(0, 10);
}

function emptyStats() {
  return {
    visits_total: 0,
    views_total: 0,
    wa_total: 0,
    visits_by_day: {},
    vendors: {},
    products: {},
    updated_at: null,
  };
}

async function handleTrackEvent(request, env) {
  if (!env.STATS_KV) {
    return jsonResponse({ ok: false, reason: "kv_not_configured" }, 200);
  }
  try {
    const body = await request.json().catch(() => ({}));
    const type = String(body.type || "").trim();
    if (!["visit", "view", "wa"].includes(type)) {
      return jsonResponse({ ok: false }, 400);
    }

    const raw = await env.STATS_KV.get("stats:global");
    const stats = raw ? { ...emptyStats(), ...JSON.parse(raw) } : emptyStats();
    const today = getArgentinaDateStr();

    if (type === "visit") {
      stats.visits_total = (stats.visits_total || 0) + 1;
      stats.visits_by_day = stats.visits_by_day || {};
      stats.visits_by_day[today] = (stats.visits_by_day[today] || 0) + 1;
      // Mantener los últimos 45 días
      const days = Object.keys(stats.visits_by_day).sort();
      if (days.length > 45) {
        for (const oldDay of days.slice(0, days.length - 45)) {
          delete stats.visits_by_day[oldDay];
        }
      }
    } else {
      const vid = String(body.vendorId || "ricky").slice(0, 50);
      const vname = String(body.vendorName || vid).slice(0, 60);
      const pid = String(body.productId || "").slice(0, 80);
      const ptitle = String(body.productTitle || pid).slice(0, 120);

      stats.vendors = stats.vendors || {};
      if (!stats.vendors[vid]) stats.vendors[vid] = { nombre: vname, views: 0, wa_clicks: 0 };
      stats.vendors[vid].nombre = vname;

      if (type === "view") {
        stats.views_total = (stats.views_total || 0) + 1;
        stats.vendors[vid].views += 1;
      } else if (type === "wa") {
        stats.wa_total = (stats.wa_total || 0) + 1;
        stats.vendors[vid].wa_clicks += 1;
      }

      if (pid) {
        stats.products = stats.products || {};
        if (!stats.products[pid]) {
          stats.products[pid] = { titulo: ptitle, vendorId: vid, vendorName: vname, views: 0, wa_clicks: 0 };
        }
        stats.products[pid].titulo = ptitle;
        stats.products[pid].vendorName = vname;
        if (type === "view") stats.products[pid].views += 1;
        if (type === "wa") stats.products[pid].wa_clicks += 1;
      }
    }

    stats.updated_at = new Date().toISOString();
    await env.STATS_KV.put("stats:global", JSON.stringify(stats));
    return jsonResponse({ ok: true });
  } catch (e) {
    return jsonResponse({ ok: false, error: e.message }, 500);
  }
}

function verifyAdminSecret(request, env) {
  if (!env.MASTER_SECRET) return false;
  const provided = (request.headers.get("X-Admin-Secret") || "").trim();
  return timingSafeEqual(provided, env.MASTER_SECRET);
}

export default {
  async fetch(request, env) {
    if (request.method === "OPTIONS") {
      return jsonResponse({ ok: true });
    }

    const url = new URL(request.url);

    if (request.method === "GET" && url.pathname === "/") {
      return jsonResponse({
        status: "ok",
        service: "Cero Comision - Portero Seguro",
        configured: Boolean(env.GITHUB_TOKEN && env.MASTER_SECRET),
        stats_enabled: Boolean(env.STATS_KV),
      });
    }

    if (request.method === "POST" && url.pathname === "/track") {
      return handleTrackEvent(request, env);
    }

    if (request.method === "GET" && url.pathname === "/stats") {
      if (!verifyAdminSecret(request, env)) {
        return jsonResponse({ message: "No autorizado." }, 403);
      }
      if (!env.STATS_KV) {
        return jsonResponse({ stats_enabled: false, stats: emptyStats() });
      }
      const raw = await env.STATS_KV.get("stats:global");
      const stats = raw ? { ...emptyStats(), ...JSON.parse(raw) } : emptyStats();
      return jsonResponse({ stats_enabled: true, today: getArgentinaDateStr(), stats });
    }

    if (request.method === "POST" && url.pathname === "/stats/reset") {
      if (!verifyAdminSecret(request, env)) {
        return jsonResponse({ message: "No autorizado." }, 403);
      }
      if (env.STATS_KV) {
        await env.STATS_KV.put("stats:global", JSON.stringify(emptyStats()));
      }
      return jsonResponse({ ok: true });
    }

    if (request.method === "GET" && url.pathname.startsWith("/p/")) {
      const globalId = decodeURIComponent(url.pathname.slice(3)).trim();
      if (globalId) {
        return handleProductPreview(env, globalId, request.url);
      }
    }

    if (request.method === "POST" && url.pathname === "/sync") {
      try {
        const auth = await verifyVendorAuth(request, env);
        if (auth.error) return jsonResponse({ message: auth.error }, auth.status);

        const { vendorId } = auth;
        const meta = await githubGetMeta(env, `${vendorId}/productos.json`);
        if (!meta || !meta.content) {
          return jsonResponse({ productos: [], imageBaseUrl: "" });
        }
        const productos = JSON.parse(base64ToUtf8(meta.content));
        const owner = (env.GITHUB_OWNER || "rick-0019").trim();
        const repo = (env.VENDORS_REPO || "vendedores-tienda").trim();
        const branch = (env.GITHUB_BRANCH || "main").trim();
        const imageBaseUrl = `https://raw.githubusercontent.com/${owner}/${repo}/${branch}/${vendorId}/imagenes/`;

        const vendorLimit = Math.max(1, Math.min(HARD_MAX_PRODUCTS, Number(auth.vendor?.limite_productos) || DEFAULT_MAX_PRODUCTS));
        return jsonResponse({ productos: Array.isArray(productos) ? productos : [], imageBaseUrl, limite_productos: vendorLimit });
      } catch (e) {
        return jsonResponse({ message: `Error al sincronizar: ${e.message}` }, 500);
      }
    }

    if (request.method === "POST" && url.pathname === "/publish") {
      try {
        const auth = await verifyVendorAuth(request, env);
        if (auth.error) return jsonResponse({ message: auth.error }, auth.status);

        const { vendorId, vendor } = auth;
        const body = await request.json();
        const productos = body.productos;
        const imagenes = Array.isArray(body.imagenes) ? body.imagenes : [];

        if (!Array.isArray(productos)) {
          return jsonResponse({ message: "Formato de productos inválido." }, 400);
        }
        const vendorLimit = Math.max(1, Math.min(HARD_MAX_PRODUCTS, Number(vendor?.limite_productos) || DEFAULT_MAX_PRODUCTS));
        if (productos.length > vendorLimit) {
          return jsonResponse({ message: `Límite de tu plan excedido: máximo ${vendorLimit} productos.` }, 400);
        }

        const allowedImages = new Set();
        for (const p of productos) {
          const imgs = Array.isArray(p.imagenes) ? p.imagenes : [];
          if (imgs.length > MAX_IMAGES_PER_PRODUCT) {
            return jsonResponse(
              { message: `Cada producto puede tener como máximo ${MAX_IMAGES_PER_PRODUCT} fotos.` },
              400
            );
          }
          for (const img of imgs) {
            if (!isSafeImageFilename(img)) {
              return jsonResponse({ message: `Nombre de imagen no permitido: ${img}` }, 400);
            }
            allowedImages.add(img);
          }
        }

        // Subir solo imágenes permitidas y válidas dentro de {vendorId}/imagenes/
        let uploadedImgs = 0;
        for (const item of imagenes) {
          const fname = item && item.filename;
          const b64 = item && item.content_base64;
          if (!fname || !b64 || !allowedImages.has(fname) || !isSafeImageFilename(fname)) {
            continue;
          }
          const padding = b64.endsWith("==") ? 2 : b64.endsWith("=") ? 1 : 0;
          const exactBytes = Math.floor((b64.length * 3) / 4) - padding;
          if (exactBytes > MAX_IMAGE_BYTES) {
            return jsonResponse({ message: `La imagen ${fname} supera el tamaño máximo permitido.` }, 400);
          }
          const wasUploaded = await githubPutBase64(
            env,
            `${vendorId}/imagenes/${fname}`,
            b64,
            `Imagen ${fname} (${vendor.nombre})`,
            exactBytes
          );
          if (wasUploaded) uploadedImgs += 1;
        }

        // Subir {vendorId}/productos.json
        const jsonStr = JSON.stringify(productos, null, 2);
        await githubPutBase64(
          env,
          `${vendorId}/productos.json`,
          utf8ToBase64(jsonStr),
          `Actualizar catalogo de ${vendor.nombre}`
        );

        return jsonResponse({
          status: "ok",
          uploaded_imgs: uploadedImgs,
        });
      } catch (e) {
        return jsonResponse({ message: `Error al publicar: ${e.message}` }, 500);
      }
    }

    return jsonResponse({ message: "Ruta no encontrada." }, 404);
  },
};

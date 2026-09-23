// craco.config.js
const path = require("path");
const http = require("http");
require("dotenv").config();

// ---- Dynamic rendering de metadados para crawlers em /c/:slug ----
// Crawlers (WhatsApp/Facebook/Twitter etc.) não executam JS. Para eles,
// entregamos HTML inicial com Open Graph/Twitter do cliente. Navegadores
// normais seguem recebendo a SPA intacta (next()).
const OG_BOT_RE = /(facebookexternalhit|whatsapp|twitterbot|linkedinbot|slackbot|telegrambot|discordbot|googlebot|bingbot|redditbot|pinterest|applebot|vkshare|embedly|skypeuripreview|w3c_validator|ia_archiver|facebot|developers\.google\.com)/i;
const OG_DEFAULT_IMAGE =
  "https://images.pexels.com/photos/13068380/pexels-photo-13068380.jpeg?auto=compress&cs=tinysrgb&dpr=2&h=650&w=940";

function ogEsc(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function ogFetchClient(slug) {
  return new Promise((resolve) => {
    const req = http.get(
      { host: "127.0.0.1", port: 8001, path: `/api/public/clientes/${encodeURIComponent(slug)}`, timeout: 2500 },
      (r) => {
        if (r.statusCode === 404) { r.resume(); return resolve(null); }
        if (r.statusCode !== 200) { r.resume(); return resolve(undefined); }
        let d = "";
        r.on("data", (c) => (d += c));
        r.on("end", () => { try { resolve(JSON.parse(d)); } catch { resolve(undefined); } });
      }
    );
    req.on("error", () => resolve(undefined));
    req.on("timeout", () => { req.destroy(); resolve(undefined); });
  });
}

function ogPickImage(c) {
  if (c.logoUrl) return c.logoUrl;
  if (c.profileUrl) return c.profileUrl;
  if (c.headerType === "image" && c.headerUrl) return c.headerUrl;
  return OG_DEFAULT_IMAGE;
}

function ogRenderHtml(c, url) {
  const nome = c.nome || "Cartão digital";
  const title = `${nome} | Cartão digital`;
  const desc =
    (c.seoDesc && c.seoDesc.trim()) ||
    (c.descricao && c.descricao.trim()) ||
    `Cartão digital de ${nome}.`;
  const img = ogPickImage(c);
  return `<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>${ogEsc(title)}</title>
<meta name="description" content="${ogEsc(desc)}"/>
<meta property="og:title" content="${ogEsc(title)}"/>
<meta property="og:description" content="${ogEsc(desc)}"/>
<meta property="og:url" content="${ogEsc(url)}"/>
<meta property="og:type" content="website"/>
<meta property="og:site_name" content="${ogEsc(nome)}"/>
<meta property="og:image" content="${ogEsc(img)}"/>
<meta name="twitter:card" content="summary_large_image"/>
<meta name="twitter:title" content="${ogEsc(title)}"/>
<meta name="twitter:description" content="${ogEsc(desc)}"/>
<meta name="twitter:image" content="${ogEsc(img)}"/>
</head><body><h1>${ogEsc(nome)}</h1><p>${ogEsc(desc)}</p><p><a href="${ogEsc(url)}">${ogEsc(url)}</a></p></body></html>`;
}

const OG_NOT_FOUND_HTML = `<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"/><title>Página não encontrada</title><meta name="robots" content="noindex"/></head><body>Página não encontrada.</body></html>`;

function setupOgMiddleware(devServer) {
  const app = devServer && devServer.app;
  if (!app || typeof app.get !== "function") return;
  app.get(/^\/c\/([a-zA-Z0-9-]+)\/?$/, async (req, res, next) => {
    const ua = req.headers["user-agent"] || "";
    if (!OG_BOT_RE.test(ua)) return next(); // navegador humano => SPA normal
    const slug = req.params[0];
    const host = req.headers["x-forwarded-host"] || req.headers.host || "";
    const url = `https://${host}/c/${slug}`;
    const c = await ogFetchClient(slug);
    if (c === undefined) return next(); // falha/timeout do backend => SPA (evita 404 transitório)
    if (!c || c.status !== "Publicado") {
      res.status(404).set("Content-Type", "text/html; charset=utf-8").send(OG_NOT_FOUND_HTML);
      return;
    }
    res.status(200).set("Content-Type", "text/html; charset=utf-8").send(ogRenderHtml(c, url));
  });
}

// Check if we're in development/preview mode (not production build)
// Craco sets NODE_ENV=development for start, NODE_ENV=production for build
const isDevServer = process.env.NODE_ENV !== "production";

// Environment variable overrides
const config = {
  enableHealthCheck: process.env.ENABLE_HEALTH_CHECK === "true",
};

function makeDevServerV5Compatible(devServerConfig) {
  const {
    https,
    onAfterSetupMiddleware,
    onBeforeSetupMiddleware,
    onListening,
    setupMiddlewares,
    ...compatibleConfig
  } = devServerConfig;

  compatibleConfig.server =
    typeof https === "object"
      ? { type: "https", options: https }
      : https
        ? "https"
        : "http";
  compatibleConfig.headers = {
    ...compatibleConfig.headers,
    "Cross-Origin-Resource-Policy": "same-origin",
  };

  if (onBeforeSetupMiddleware || setupMiddlewares) {
    compatibleConfig.setupMiddlewares = (middlewares, devServer) => {
      if (onBeforeSetupMiddleware) {
        onBeforeSetupMiddleware(devServer);
      }

      return setupMiddlewares
        ? setupMiddlewares(middlewares, devServer)
        : middlewares;
    };
  }

  compatibleConfig.onListening = (devServer) => {
    devServer.close ??= (callback) => devServer.stopCallback(callback);

    if (onListening) {
      onListening(devServer);
    }
    if (onAfterSetupMiddleware) {
      onAfterSetupMiddleware(devServer);
    }
  };

  return compatibleConfig;
}

// Conditionally load health check modules only if enabled
let WebpackHealthPlugin;
let setupHealthEndpoints;
let healthPluginInstance;

if (config.enableHealthCheck) {
  WebpackHealthPlugin = require("./plugins/health-check/webpack-health-plugin");
  setupHealthEndpoints = require("./plugins/health-check/health-endpoints");
  healthPluginInstance = new WebpackHealthPlugin();
}

let webpackConfig = {
  eslint: {
    configure: {
      extends: ["plugin:react-hooks/recommended"],
      rules: {
        "react-hooks/rules-of-hooks": "error",
        "react-hooks/exhaustive-deps": "warn",
      },
    },
  },
  webpack: {
    alias: {
      '@': path.resolve(__dirname, 'src'),
    },
    configure: (webpackConfig) => {

      // Add ignored patterns to reduce watched directories
        webpackConfig.watchOptions = {
          ...webpackConfig.watchOptions,
          ignored: [
            '**/node_modules/**',
            '**/.git/**',
            '**/build/**',
            '**/dist/**',
            '**/coverage/**',
            '**/public/**',
        ],
      };

      // Add health check plugin to webpack if enabled
      if (config.enableHealthCheck && healthPluginInstance) {
        webpackConfig.plugins.push(healthPluginInstance);
      }
      return webpackConfig;
    },
  },
};

webpackConfig.devServer = (devServerConfig) => {
  // Add health check endpoints if enabled
  if (config.enableHealthCheck && setupHealthEndpoints && healthPluginInstance) {
    const originalSetupMiddlewares = devServerConfig.setupMiddlewares;

    devServerConfig.setupMiddlewares = (middlewares, devServer) => {
      // Call original setup if exists
      if (originalSetupMiddlewares) {
        middlewares = originalSetupMiddlewares(middlewares, devServer);
      }

      // Setup health endpoints
      setupHealthEndpoints(devServer, healthPluginInstance);

      return middlewares;
    };
  }

  return devServerConfig;
};

// Wrap with visual edits (automatically adds babel plugin, dev server, and overlay in dev mode)
if (isDevServer) {
  try {
    const { withVisualEdits } = require("@emergentbase/visual-edits/craco");
    webpackConfig = withVisualEdits(webpackConfig);
  } catch (err) {
    if (err.code === 'MODULE_NOT_FOUND' && err.message.includes('@emergentbase/visual-edits/craco')) {
      console.warn(
        "[visual-edits] @emergentbase/visual-edits not installed — visual editing disabled."
      );
    } else {
      throw err;
    }
  }
}

const configureDevServer = webpackConfig.devServer;
webpackConfig.devServer = (devServerConfig) => {
  const cfg = makeDevServerV5Compatible(configureDevServer(devServerConfig));
  const priorSetup = cfg.setupMiddlewares;
  cfg.setupMiddlewares = (middlewares, devServer) => {
    const result = priorSetup ? priorSetup(middlewares, devServer) : middlewares;
    setupOgMiddleware(devServer);
    return result;
  };
  return cfg;
};

module.exports = webpackConfig;

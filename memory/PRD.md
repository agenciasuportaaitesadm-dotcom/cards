# Digital Cards IA — PRD

## Problema / Visão
SaaS (PT-BR) para criação e gerenciamento de cartões digitais profissionais. Cada negócio tem uma página pública (mini site) sóbria e mobile-first para compartilhar contato, redes sociais, localização e avaliações via um único link.

## Personas
- **Administrador da agência** (proprietário): cria e gerencia os cartões dos clientes no painel `/admin`.
- **Visitante do mini site**: abre `/c/:slug` pelo WhatsApp/Instagram e interage com os botões.
- **Lead da landing page**: interessado em contratar o serviço.

## Arquitetura
- Frontend React (CRA) + Tailwind + shadcn/ui. Rotas: `/` (landing), `/admin` (painel protegido), `/demo/cliente-exemplo` (demo), `/c/:slug` (mini site público).
- Backend FastAPI (`/api`) + MongoDB (motor). Auth JWT (bcrypt, HS256). Object storage Emergent para mídia.
- Paleta azul-violeta (indigo), tema claro na landing/admin, tema escuro no mini site.

## Requisitos estáticos
- Landing de conversão; painel com Visão geral, Clientes, Novo cliente, Aparência, Configurações.
- Mini site independente (não redireciona para a landing).
- Somente admin autenticado gerencia dados/mídia; páginas/arquivos públicos sem login.

## Implementado (histórico)
- 2026-06: MVP visual — landing, painel demo, mini site `/demo/cliente-exemplo` (dados mockados).
- 2026-06: Link "Acesso administrativo" no rodapé.
- 2026-06: Persistência de clientes (MongoDB CRUD) + página pública `/c/:slug` renderizada dos dados salvos; seed "Studio Exemplo" (slug único, validação). Botões "Abrir mini site"/"Copiar link".
- 2026-06: Autenticação (login/me/logout) protegendo `/admin` e endpoints de clientes; admin único seedado (agenciasuportaaitesadm@gmail.com). Tela de login PT-BR, sessão persistente, "Encerrar sessão".
- 2026-06: "Segurança da conta" (Configurações) — troca de senha com validação (senha atual, mín. 8, confirmação), logout após sucesso; seed não sobrescreve senha alterada.
- 2026-06: **Upload real de mídia** (logo, foto de perfil, cabeçalho imagem/vídeo) via object storage. Referência (URL) salva no doc do cliente; binário fora do Mongo. Validação tipo/tamanho (imagem 5MB, vídeo 25MB) no front e back. `GET /api/files/{path}` público; `POST /api/media/upload` autenticado. CardTemplate renderiza vídeo (mute/loop/controls + fallback imagem/default), logo e foto de perfil condicionalmente.
- 2026-06: **Busca e filtros na lista de clientes** (aba Clientes): busca por nome ou slug, filtro por status (Todos/Publicado/Rascunho), botão "Limpar", contador "Mostrando X de Y clientes", estado vazio específico para filtro sem resultados. Filtragem client-side (sem nova estrutura de banco). KPIs da Visão geral preservam os totais reais. Testado (32 pytest + 12/12 cenários UI, desktop e mobile).
- 2026-06: **QR Code do mini site** (aba Clientes): ação "QR Code" por cliente publicado abre modal (nome, QR gerado no frontend via lib `qrcode`, URL pública `origin/c/slug`, botões Baixar PNG / Copiar link / Fechar; download `qrcode-{slug}.png`). Rascunho: botão desabilitado com explicação. Sem endpoint novo, sem alteração de modelo/DB; QR codifica apenas a URL pública. Testado (32 pytest + 22/22 checks UI, desktop e mobile).
- 2026-06: **Correção do mini site público + formulário de mídia**: (1) botão único reutilizável `.dc-action` — todos os botões usam a cor do tema no fundo/borda/hover/foco; (2) contraste automático (WCAG) de texto/ícone para botões e textos do card; (3) vídeo de cabeçalho `object-contain` vertical/horizontal sem cortar/deformar; (4) botão de som (mudo/som) funcional, autoplay muted; (5) logomarca removida do form/template/pública (perfil e cabeçalho preservados); (6) foto de perfil circular abaixo da mídia sem sobrepor; (7) crop/zoom/reposição (react-easy-crop) antes de enviar perfil (1:1) e capa (3:2), enviando imagem já enquadrada ao endpoint existente; (8) nome preservado + SEO pt-BR no mini site (lang/title/description). Testado (32 pytest + 74/74 asserções UI, 3 temas, desktop e mobile).
- 2026-10-14: **QR Codes dinâmicos comerciais (MVP)** — coleção `db.qrcodes` (índice único em `token`), modelo DynamicQR (id, nome, token imutável `secrets.token_urlsafe`, tipo google/whatsapp/pix/instagram/facebook/tiktok/url, targetUrl editável, clienteId opcional, ativo, createdAt/updatedAt). CRUD autenticado `/api/qrcodes` (POST/GET/GET id/PUT/DELETE) com validação de destino no servidor (só http/https, regras de domínio por tipo, bloqueio de javascript:/data:/vbscript:/file:). Redirect público `GET /api/r/{token}` → 302 (Cache-Control no-store) / 404 se inativo ou inexistente, sem log nem contador. Aba "QR Codes" no Admin (lista, form, ativar/desativar, excluir, diálogo com QR de `https://digitalcardsia.com.br/api/r/{token}`, copiar, baixar `qr-{token}.png`). Testes: `backend/tests/test_qrcodes.py` 35/35 + fluxo de UI completo no preview. Next.js, mini sites, login, leads, cupons e uploads não foram alterados.

- 2026-10-14: Deploy do projeto React/FastAPI concluído sem alteração de código/banco. Em `digital-cards-ia.emergent.host`: aba QR Codes, `/api/r/{token}`, login e mini sites OK. Em `digitalcardsia.com.br`: `/api` já tem as rotas de QR, mas `/admin` é servido por um app Next.js (outro deploy) sem a aba QR Codes.

- 2026-10-14: **codigoInterno nos QR Codes** (somente backend, sem deploy) — código humano `QR-0001…` gerado no servidor via contador atômico `db.counters` (_id "qrcodes"), índice único; ignorado se enviado pelo cliente; não muda ao editar. Backfill de QRs antigos (startup e GET /api/qrcodes) sem alterar outros campos. Busca `GET /api/qrcodes?q=` por codigoInterno/nome/token. QR pode ser criado sem cliente e sem destino (`targetUrl` null) → `/api/r/{token}` 404 até configurar destino. Testes: 59/59 (qrcodes + auth + clientes).

- 2026-10-14: Deploy do backend com codigoInterno concluído (emergent.host e /api de digitalcardsia.com.br). O QR real "Avaliação Google" já existente em produção recebeu QR-0001 pelo backfill, sem outras alterações. Nenhum dado de teste criado em produção.

- 2026-10-29: **Catálogo WhatsApp — backend modular** (sem deploy, sem frontend). Novo módulo `backend/catalog.py` (factory `build_catalog_router(db, require_auth)`, sem dependência de internals do server). Coleções `catalog_settings` (1 por cliente, únicos clienteId/slug), `catalog_categories`, `catalog_products`. Admin JWT: settings GET/PUT por clienteId, categorias e produtos CRUD com escopo clienteId+catalogId (clienteId/catalogId imutáveis; categoria deve ser do mesmo catálogo; excluir categoria desvincula produtos). Público: `/api/public/catalog/{slug}` (+ /categories, /products) — só ativos; produto em categoria inativa oculto; catálogo inativo 404; sem datas/clienteId. Validação: nomes obrigatórios, preço ≥0 numérico, imagemUrl só http/https. Testes: `tests/test_catalog.py` + regressão 65/65.

- 2026-10-29: Deploy do backend do Catálogo WhatsApp concluído (emergent.host e /api de digitalcardsia.com.br). /api/ 200, /api/public/catalog/slug-inexistente 404, rotas admin 401 sem login. Nenhum dado de teste criado em produção.

- 2026-11-14: **Login individual de clientes do Catálogo** (somente backend, sem deploy). Novo `backend/catalog_accounts.py`: coleção `catalog_accounts` (1 por cliente, e-mail único, bcrypt, role catalog_client, mustChangePassword) + `catalog_login_attempts` (bloqueio 15 min após 5 falhas). Admin JWT: POST /api/catalog/accounts, GET/PUT /api/catalog/accounts/{clienteId}, POST .../reset-password (senha definida pelo admin, nunca retornada). Cliente: POST /api/catalog/auth/login, GET /me, POST /logout, POST /change-password; token Bearer próprio (type catalog_access, sub, clienteId, role, exp, ver=updatedAt → desativar/redefinir/editar invalida sessões). `catalog.py` passou a aceitar admin ou catalog_client; cliente fica preso ao próprio clienteId (clienteId do navegador ignorado, outro cliente → 404); token de cliente é recusado (401) nas rotas do admin. Testes 61/61.
- 2026-11-18: **Catálogo: visibilidade, galeria e links** (somente backend, sem deploy). RCA (leitura do banco de produção): dados consistentes, 0 registros inconsistentes; o produto do admin foi gravado no catálogo do cliente `agenciasuport` (A) e a conta do cliente está vinculada a `modelocaminhoesrecuperadora` (B) — eram catálogos diferentes. Hardening: listagens admin/cliente agora filtram pelo catalogId real do cliente (resolvido via catalog_settings) + clienteId; `/catalog/auth/me` retorna catalogId e catalogSlug; novo `GET /api/catalog/integrity` (admin, somente leitura). Galeria: `imageUrls` (0–8, ordem preservada, http/https, sem base64) + `imagemUrl` = 1ª foto (compatível com legados, sem regravar). Upload: `POST /api/catalog/media/upload` reutiliza upload_media e marca `files.catalogClienteId`; cliente só usa arquivos próprios (/api/files/) ou URLs externas. Links: `slug` de produto único por catálogo (sem acento, sufixo -2, -3; não muda ao renomear; backfill), `path` `/catalogo/{slug}/produto/{produtoSlug}`; público `GET /api/public/catalog/{slug}/products/{produtoSlug}`. Testes 67/67.

## Backlog (prioridade)
- P1: Frontend do login do cliente e painel do catálogo.
- P1: Frontend do Catálogo (painel + página pública com fechamento pelo WhatsApp).
- P1: Frontend da aba QR Codes ainda não mostra codigoInterno/busca e exige destino no formulário; editar um QR sem destino pelo painel pode falhar (targetUrl null) — ajustar quando autorizado.
- P0: Decidir como a aba QR Codes chega ao /admin de digitalcardsia.com.br (o frontend do domínio é Next.js) e confirmar que o /api do domínio usa o mesmo banco do emergent.host.
- P1: QR Codes — multilink, estatísticas de acesso (fora do MVP por decisão do usuário).
- P2: POST /api/leads validar nome+telefone e retornar objeto Lead completo (anti-spam/DX).
- P2: DELETE /api/leads/{id} para limpeza; validação backend de lead (nome+telefone).
- P2: Aba "Aparência" funcional (tema padrão para novos cartões).
- P2: Soft-delete de arquivos órfãos; StreamingResponse para vídeos grandes.
- P2: Exibir nome original do arquivo (parcialmente feito) e refatorar Admin.jsx/server.py em módulos.

## Credenciais de teste
Ver `/app/memory/test_credentials.md`.


---

## Changelog — Junho/2026: OG dinâmico (Etapa 1 incremental)

### Correção de segurança (projeto React/CRACO atual — /app/backend)
- `GET /api/public/clientes/{slug}` agora exige `status == "Publicado"`. Rascunho e slug inexistente → HTTP 404 sem vazar dados.
- Testes adicionados em `backend/tests/test_clientes.py`: `test_public_rascunho_returns_404`, `test_public_publicado_then_rascunho_toggle`. pytest test_clientes.py: **10/10 passou**.
- Nenhuma outra rota, frontend, login, leads ou cupons alterados.

### Novo projeto Next.js isolado (/app/next-frontend) — SOMENTE /c/[slug]
- Scaffold Next 14 App Router + Tailwind mínimo, isolado; projeto React/CRACO atual intacto e no ar.
- Server Component `app/c/[slug]/page.js` faz fetch server-side do backend e `generateMetadata()` gera title/description/og:*/twitter:* no HTML inicial (sem depender de JS).
- Bloqueio de Rascunho/inexistente com `notFound()` (404 real).
- Imagem OG: logoUrl → profileUrl → headerUrl (se não vídeo) → fallback.
- Env: `NEXT_PUBLIC_SITE_URL` (og:url), `BACKEND_INTERNAL_URL` (fetch). Domínio não fica fixo no código.
- Reaproveitados sem redesign: `CardTemplate.jsx`, `lib/themeContrast.js`.
- Validação por curl no preview local (porta 3100): 9/9 cenários OK (WhatsApp/Facebook UA com metadados, escaping & < > " ', vídeo não vira og:image, Rascunho/inexistente 404 sem leak, navegador normal funcional). Domínio de produção NÃO alterado.

### Pendente (próximas etapas, não iniciadas)
- Preview público / deploy do projeto Next requer criar um job/deploy Next.js separado na plataforma Emergent (ação de plataforma).
- Migração de Landing, Admin, DemoCard, leads, cupons, uploads — não iniciada por decisão do usuário.


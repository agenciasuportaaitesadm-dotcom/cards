# Deploy do preview Next.js (somente rota pública /c/[slug])

Este projeto NÃO pode ser publicado a partir do job React/CRACO atual.
Motivo oficial (suporte Emergent): cada job é vinculado a um único template e o
ingress de preview só expõe as portas 3000 (frontend) e 8001 (backend /api).
Next.js exige um job com template Next.js (deploy em Kubernetes/SSR).

## Passo a passo (o usuário executa)

1. No job ATUAL (React), usar "Save to GitHub" no input do chat para enviar todo o
   repositório ao GitHub (inclui esta pasta `next-frontend/`).
2. Criar um NOVO job na Emergent usando o template **Next.js**.
3. No novo job, importar/copiar o conteúdo desta pasta `next-frontend/` para a raiz do
   frontend Next do novo job (app/, components/, lib/, *.config.js, package.json).
4. Definir as variáveis de ambiente (Secrets) do novo job conforme abaixo.
5. O novo job gera automaticamente uma URL pública de preview:
   `https://<novo-slug>.preview.emergentagent.com` — que serve SSR e pode ser testada
   com curl usando User-Agent do WhatsApp/Facebook.

## Variáveis de ambiente do NOVO job Next.js

- `BACKEND_INTERNAL_URL=https://digital-cards-ia.preview.emergentagent.com`
  (URL pública do backend FastAPI do job React atual — mesmos clientes/MongoDB;
   usada no fetch server-side do Server Component)
- `NEXT_PUBLIC_BACKEND_URL=https://digital-cards-ia.preview.emergentagent.com`
- `NEXT_PUBLIC_SITE_URL=https://<novo-slug>.preview.emergentagent.com`
  (preencher com a URL pública de preview do novo job; usada em og:url)

Observação: o backend já foi endurecido para expor apenas clientes com
`status == "Publicado"` na rota `/api/public/clientes/{slug}` (Rascunho/inexistente => 404).

## Testes a rodar na URL pública do novo job (não usar localhost)

```
BASE=https://<novo-slug>.preview.emergentagent.com
curl -A "WhatsApp/2.23" -L -s "$BASE/c/studio-exemplo" | grep -i 'og:\|twitter:\|<title>'
curl -A "facebookexternalhit/1.1" -L -s -o /dev/null -w "%{http_code}\n" "$BASE/c/studio-exemplo"
curl -A "WhatsApp/2.23" -s -o /dev/null -w "%{http_code}\n" "$BASE/c/<slug-rascunho>"   # 404
curl -A "WhatsApp/2.23" -s -o /dev/null -w "%{http_code}\n" "$BASE/c/nao-existe-xyz"     # 404
curl -A "Mozilla/5.0 Chrome/125" -s "$BASE/c/studio-exemplo" | grep -o 'card-business-name'  # navegador normal
```

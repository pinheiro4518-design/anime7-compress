# anime7 — API de compressão de vídeo

API interna (Flask + FFmpeg/H.265) que reduz episódios pro tamanho-alvo (padrão 99MB)
com o mínimo de perda de qualidade possível. Feita pra rodar separada do site — o
Hostinger não permite `shell_exec`/FFmpeg, então isso mora no Render.com (grátis).

## Deploy no Render.com

1. Crie uma conta grátis em render.com (sem cartão).
2. Suba esta pasta (`compress-api/`) pra um repositório no GitHub — pode ser pela
   própria interface web do GitHub (Add file → Upload files), sem precisar instalar git.
3. No Render: **New +** → **Web Service** → conecte o repositório.
4. Render detecta o `Dockerfile` automaticamente. Configure:
   - **Instance Type**: Free
   - **Environment Variable**: `COMPRESS_API_KEY` = uma senha longa aleatória (é o que
     protege a API de qualquer pessoa na internet chamar ela — o site vai enviar essa
     mesma chave em todo pedido)
5. Deploy. Quando terminar, você recebe uma URL tipo `https://anime7-compress.onrender.com`.
6. Me passa essa URL + a `COMPRESS_API_KEY` que você definiu, que eu conecto no site.

## Limitações do plano grátis do Render

- "Dorme" depois de ~15min sem uso — a primeira chamada depois disso demora uns 30s
  pra acordar o serviço.
- RAM limitada (512MB) — se um vídeo muito grande/alta resolução der erro de memória,
  pode ser preciso reduzir a resolução antes de comprimir, ou trocar `-preset slow`
  por `-preset medium`/`fast` (mais rápido, usa menos RAM, qualidade um pouco menor).
- Teto de horas de uso por mês — uso ocasional não deve esbarrar nisso.

## Testar localmente (se tiver Docker)

```
cd compress-api
docker build -t anime7-compress .
docker run -p 5000:5000 -e COMPRESS_API_KEY=teste123 anime7-compress
curl -X POST http://localhost:5000/api/compress -H "X-Api-Key: teste123" -F "video=@episodio.mp4" -F "target_size=99"
```

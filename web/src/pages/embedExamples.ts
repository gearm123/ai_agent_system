/** Code a customer's server and pages need to show the embedded assistant. */
export const EMBED_SCRIPT = `<script src="${window.location.origin}/admin-embed.js" data-token-url="/api/assistant-token" async></script>`;
export const embedNode = (companyId: string) => `const crypto = require("crypto");
const b64 = (buf) => Buffer.from(buf).toString("base64url");
app.get("/api/assistant-token", (req, res) => {
  const body = b64(JSON.stringify({
    company_id: "${companyId}",
    email: req.user.email,
    exp: Math.floor(Date.now() / 1000) + 600,
  }));
  const sig = b64(crypto.createHmac("sha256", process.env.EMBED_SECRET).update(body).digest());
  res.json({ token: body + "." + sig });
});`;
export const embedPython = (companyId: string) => `import base64, hashlib, hmac, json, os, time

def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

@app.get("/api/assistant-token")
def assistant_token(user=Depends(current_user)):
    body = b64(json.dumps({
        "company_id": "${companyId}",
        "email": user.email,
        "exp": int(time.time()) + 600,
    }).encode())
    sig = b64(hmac.new(os.environ["EMBED_SECRET"].encode(), body.encode(), hashlib.sha256).digest())
    return {"token": body + "." + sig}`;
export const EMBED_PHP = `<?php
function b64($raw) { return rtrim(strtr(base64_encode($raw), '+/', '-_'), '='); }
$body = b64(json_encode([
    'company_id' => 'YOUR_COMPANY_ID',
    'email' => $currentUser->email,
    'exp' => time() + 600,
]));
$sig = b64(hash_hmac('sha256', $body, getenv('EMBED_SECRET'), true));
header('Content-Type: application/json');
echo json_encode(['token' => $body . '.' . $sig]);`;

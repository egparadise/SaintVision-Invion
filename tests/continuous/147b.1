& {
$ErrorActionPreference = 'Stop'
$python = '<승인된 Python의 절대 경로>'
$repo = '<후보 저장소 폴더의 절대 경로>'
$src = '<옮겨 온 product.pub의 절대 경로>'
$fingerprint = '<PC3 화면에서 적은 지문 64자>'
if (($python + $repo + $src) -match '[<>]' -or $fingerprint -cnotmatch '^[0-9a-f]{64}$') { throw '중단: 빈칸이나 지문을 확인하세요' }
$code = "import sys, os, pathlib; sys.path[:0] = [sys.argv[1], str(pathlib.Path(sys.argv[1]).parent / 'deploy/lan')]; from cryptography.hazmat.primitives import serialization as s; from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey as K; from node_issuance_authority import append; from node_bootstrap_windows import TRUST, secure; from node_transition_approval import digest, require; k = s.load_pem_public_key(pathlib.Path(sys.argv[2]).read_bytes()); require(isinstance(k, K), 'type'); require(digest(k.public_bytes(s.Encoding.DER, s.PublicFormat.SubjectPublicKeyInfo)) == sys.argv[3], 'pin'); d = secure(TRUST / 'issuance'); t = [d / 'product.pub', d / 'product.spki-sha256']; v = [k.public_bytes(s.Encoding.PEM, s.PublicFormat.SubjectPublicKeyInfo), (sys.argv[3] + chr(10)).encode()]; require(not t[1].exists() and (not t[0].exists() or t[0].read_bytes() == v[0]), 'exists'); put = lambda p, b: (append(n := p.with_name(p.name + '.new-' + os.urandom(6).hex()), b), os.rename(n, p)); [put(p, b) for p, b in zip(t, v) if not p.exists()]; [secure(p) for p in t]; print('PUBLIC_KEY_INSTALLED product', sys.argv[3])"
& $python -B -c $code (Join-Path $repo 'tools') $src $fingerprint
if ($LASTEXITCODE) { throw '중단: 설치하지 못했습니다. 지문, 기존 파일, 폴더 권한을 확인하세요' }
}

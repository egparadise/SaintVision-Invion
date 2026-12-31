# 1) 원본 서버 백업 (--file 방식 · transferSha256과 pinConfirmed=false 출력; 0089는 --revision 0089_project_authority)
python tools/pc3_restore.py backup --directory fixture --revision 0074_device_withdrawal
# - 전환 후 또는 전환 전 DB 권한에 원장 운영자가 이미 있으면 backup·restore 양쪽에 --ledger-owner fixture 동일 추가
# - 전환 후 11단계 첫 기록 전 새 0089 백업은 반드시 root로 실행(--approval·--signature 파일 root 소유 및 PGSERVICE root 읽기 가능 필수): --revision 0089_project_authority --ledger-owner fixture --approval fixture --signature fixture 추가

# 2) 별도 Linux 검증 서버 격리 복원 검증 (네트워크 없음 · 원본과 같은 sha256 이미지 ID 필수 · --manifest-sha256에는 backup의 transferSha256 전달)
python tools/pc3_restore.py restore --directory fixture --manifest-sha256 fixture --image sha256:fixture
# - 11단계용은 위 --ledger-owner fixture 및 --restore-report fixture 추가
# - 종료 0, pinConfirmed=true, contentMatched=true일 때만 출력된 manifestSha256과 archiveSha256을 확정 핀으로 기록

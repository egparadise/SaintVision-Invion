set +x
umask 077
kit='<승인한 외부 도구 폴더>'
repo='<제품 저장소>'
py='<승인한 python 절대 경로>'
sha='<승인 후보 Git 전체 SHA>'
service='<이 대상 전용 서비스 파일>'
pass='<이 대상 전용 암호 파일>'
bundle='<이전 묶음 폴더>'
ref='<독립 기준 ref.json>'
refpin='<검토자가 고정한 기준 SHA-256>'
space_record='<독립 승인한 작업 공간 표별 건수와 내용 지문 파일>'
space_pin='<그 파일의 승인 SHA-256>'
manifest=''
target=''
move() (
  set -euo pipefail
  cd -P "$kit"
  echo '24abfdd431e8d9d99dac5a05b923b8fb00ca7cafab23a5e981921fa0a311ebbc  move.sh' | sha256sum -c
  env -i PATH=/usr/lib/postgresql/16/bin:/usr/bin:/bin HOME=/root SPACE_RECORD="$space_record" SPACE_PIN="$space_pin" REPO="$repo" APPROVED_SHA="$sha" PYTHON_BIN="$py" PGSERVICE=move PGSERVICEFILE="$service" PGPASSFILE="$pass" BUNDLE="$bundle" REF_FILE="$ref" REF_PIN="$refpin" MANIFEST="$manifest" TARGET="$target" bash ./move.sh "$@"
)

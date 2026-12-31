bash -euo pipefail -c '
  folder="${1:?사본 폴더 미지정}" out="${2:?출력 파일 미지정}"
  test -d "$folder"
  test ! -L "$folder"
  test -r "$folder"
  test -x "$folder"
  links="$(find "$folder" -type l)"
  test -z "$links"
  files="$(find "$folder" -type f)"
  test -n "$files"
  python tools/on_site_evidence.py objects --folder "$folder" --out "$out"
' _ 'copy' 'out.json'

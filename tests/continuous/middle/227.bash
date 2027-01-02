( start || exit
T='<검토한 pc2_code_check.py 절대 경로>'
CHECK='<외부 승인 목록의 64자리 값>' OPERATOR='<콘솔 로그인 사용자>'
filled "$T" "$CHECK" "$OPERATOR"; files "$T"
[[ $T = /* && $(id -u) = 0 && $CHECK =~ ^[0-9a-f]{64}$ && $(sha256sum <"$T") = "79898cdda623f91247807f6fd18c9aeb5b9417c4f72688ee312cdf57b7aa0ab4  -" ]] || exit 2
[[ $(type -P sudo) = /usr/bin/sudo && $(type -P python3) = /usr/bin/python3 ]] || exit 2
/usr/bin/python3 -ISB "$T" "$CHECK" "$OPERATOR"
)

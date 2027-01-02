( start || exit
PC='<PC1, PC2, PC3, PC4 중 하나>'
SHA='<제품 승인 커밋 40자>'
TREE='<제품 승인 트리 40자>'
PIN='<별도 승인한 이 PC의 approval.json SHA-256>'
[[ $EUID == 0 && $PC =~ ^PC[1-4]$ && $SHA =~ ^[0-9a-f]{40}$ && $TREE =~ ^[0-9a-f]{40}$ && $PIN =~ ^[0-9a-f]{64}$ ]]
D=/root/sv-images
TOOL=$D/receive_images.py
files "$TOOL" "$D/approval.json"
[[ $(realpath -e "$D") == "$D" && $(stat -c '%u:%a' "$D") == 0:700 ]]
[[ $(stat -c '%u:%a:%h' "$TOOL") == 0:600:1 ]]
[[ $(sha256sum < "$TOOL") == '7d91ed414cbec91d44f5de71625361f6ac6267c9508fefbc6d5a79e72624df17  -' ]]
[[ $(git -C /opt/saintvision/repo rev-parse HEAD) == "$SHA" && $(git -C /opt/saintvision/repo rev-parse 'HEAD^{tree}') == "$TREE" ]]
python3 -IB "$TOOL" "$PC" "$D" "$PIN" "$SHA" "$TREE"
)

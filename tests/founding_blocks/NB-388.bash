( start || exit
PC='<케이스에서 본 번호 PC1, PC2, PC4, PC5 가운데 하나>'
NODE='<대상 PC 앞이나 사고 기록에서 본 노드 ID>'
SEEN='<대상 PC에서 본 제조사와 모델 또는 일련번호>'
COMMITS='auto'
filled "$PC" "$NODE" "$SEEN" "$COMMITS"
removal target "$PC" "$NODE" "$SEEN" "$COMMITS"
)

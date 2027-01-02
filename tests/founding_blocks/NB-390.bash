( start || exit
NODE='<NB-388의 노드 ID>'
REQUESTER='<요청자 UUID. NB-49에 적을 것과 같게>'
AUTHOR='<현장을 본 사람의 UUID. 요청자와 다른 사람>'
filled "$NODE" "$REQUESTER" "$AUTHOR"
removal onsite "$NODE" "$REQUESTER" "$AUTHOR"
)

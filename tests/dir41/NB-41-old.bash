export DIR='<이탈 작업 폴더>'
export REG='/etc/saintvision/revocations.json'
ready DIR
files "$REG" && echo "REG=$REG" || unset REG

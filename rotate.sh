# 실행 전 export NEXT=<새인증서폴더> OLD=<기존백업새폴더> (필요 시 TLS_ENV_FILE, GATEWAY_COMPOSE 지정)
printf '%s  %s\n' '96d58fa1a5914b0fd02c315ab2eb76920fe9fc3b71f792df00faf9978ae0259b' './rotate-upload-tls.sh' | sha256sum -c - \
  && bash './rotate-upload-tls.sh'

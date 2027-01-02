ARG BASE
FROM ${BASE}
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -yqq openssh-server sudo adduser openssl procps python3-venv python3-cryptography cron >/dev/null
RUN mkdir -p /run/sshd /opt/saintvision && python3 -m venv /opt/saintvision/venv && /opt/saintvision/venv/bin/pip -q install cryptography==46.0.3 \
 && adduser --quiet --disabled-password --gecos '' owner && echo 'owner ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/zz-trial && chmod 440 /etc/sudoers.d/zz-trial \
 && printf '#!/bin/sh\necho NTPSynchronized=yes\n' > /usr/bin/timedatectl && chmod 755 /usr/bin/timedatectl && install -d -m 755 /etc/saintvision
COPY product/ /opt/saintvision/repo/
COPY product/tools /opt/saintvision/tools
COPY product/deploy/lan /opt/saintvision/deploy/lan
RUN chmod -R go-w /opt/saintvision
CMD ["/bin/sh","-c","rm -f /etc/ssh/ssh_host_*; ssh-keygen -qA; exec /usr/sbin/sshd -D -e"]

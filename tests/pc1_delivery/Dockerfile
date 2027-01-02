ARG VERSION
FROM ubuntu:${VERSION}
RUN apt-get update -qq && apt-get install -yqq --no-install-recommends python3 python3-pexpect openssh-client openssh-server procps && useradd -m trial && mkdir -p /run/sshd && ssh-keygen -A
COPY access.sh images.sh root.py key.sh verify.sh test_delivery.py pc1_delivery.py /tmp/
WORKDIR /home/trial
CMD ["/bin/sh","-ec","/usr/sbin/sshd -o ListenAddress=127.0.0.1 && runuser -u trial -- python3 -B /tmp/test_delivery.py && python3 -B /tmp/root.py"]

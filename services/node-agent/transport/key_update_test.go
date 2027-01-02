package transport

import (
	"bufio"
	"bytes"
	"context"
	"crypto/aes"
	"crypto/cipher"
	"crypto/hmac"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"encoding/binary"
	"encoding/hex"
	"net"
	"strings"
	"testing"
	"time"
)

// expandLabel is HKDF-Expand-Label (RFC 8446, 7.1) with an empty context, for
// outputs no longer than one SHA-256 block.
func expandLabel(secret []byte, label string, size int) []byte {
	info := binary.BigEndian.AppendUint16(nil, uint16(size))
	info = append(info, byte(len("tls13 "+label)))
	info = append(info, "tls13 "+label...)
	info = append(info, 0, 1)
	mac := hmac.New(sha256.New, secret)
	mac.Write(info)
	return mac.Sum(nil)[:size]
}

// keyUpdates finishes a handshake and then sends eight KeyUpdate messages in one
// record (GO-2026-4870, CVE-2026-32283). crypto/tls cannot write such a record, so
// the client traffic key comes from the key log of this disposable connection.
func keyUpdates(t *testing.T, s *setup, address string, cert *tls.Certificate) net.Conn {
	t.Helper()
	raw, err := net.DialTimeout("tcp", address, 2*time.Second)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = raw.Close() })
	_ = raw.SetDeadline(time.Now().Add(3 * time.Second))
	roots := x509.NewCertPool()
	roots.AppendCertsFromPEM(s.ca.pem)
	var keys bytes.Buffer
	config := &tls.Config{RootCAs: roots, ServerName: "127.0.0.1", MinVersion: tls.VersionTLS13, KeyLogWriter: &keys}
	if cert != nil {
		config.Certificates = []tls.Certificate{*cert}
	}
	client := tls.Client(raw, config)
	if err = client.Handshake(); err != nil {
		t.Fatal(err)
	}
	if suite := client.ConnectionState().CipherSuite; suite != tls.TLS_AES_128_GCM_SHA256 {
		t.Fatalf("this test speaks TLS_AES_128_GCM_SHA256, not %s", tls.CipherSuiteName(suite))
	}
	var secret []byte
	for lines := bufio.NewScanner(&keys); lines.Scan(); {
		if field := strings.Fields(lines.Text()); field[0] == "CLIENT_TRAFFIC_SECRET_0" {
			secret, _ = hex.DecodeString(field[2])
		}
	}
	if len(secret) != sha256.Size {
		t.Fatal("no client traffic secret")
	}
	block, err := aes.NewCipher(expandLabel(secret, "key", 16))
	if err != nil {
		t.Fatal(err)
	}
	seal, err := cipher.NewGCM(block)
	if err != nil {
		t.Fatal(err)
	}
	// KeyUpdate(24), length 1, update_requested(1); then the handshake content type.
	plain := append(bytes.Repeat([]byte{24, 0, 0, 1, 1}, 8), 22)
	header := binary.BigEndian.AppendUint16([]byte{23, 3, 3}, uint16(len(plain)+seal.Overhead()))
	// The first record under this key has sequence number zero, so the IV is the nonce.
	if _, err = raw.Write(seal.Seal(header, expandLabel(secret, "iv", 12), plain, header)); err != nil {
		t.Fatal(err)
	}
	return raw
}

// Every connection slot is taken by a peer that sends the record above and then stays
// silent. The listener's own time limits must give the slots back.
func TestKeyUpdateRecordsReleaseEveryConnectionSlot(t *testing.T) {
	for _, test := range []struct {
		name string
		cert bool
	}{{"without a client certificate", false}, {"with a valid client certificate", true}} {
		t.Run(test.name, func(t *testing.T) {
			s := fixture(t)
			listener, err := net.Listen("tcp", "127.0.0.1:0")
			if err != nil {
				t.Fatal(err)
			}
			ctx, cancel := context.WithCancel(context.Background())
			done := make(chan error, 1)
			go func() { done <- Serve(ctx, listener, s.server.TLS, Handler(s.authority, s.runner)) }()
			t.Cleanup(func() {
				cancel()
				select {
				case <-done:
				case <-time.After(12 * time.Second):
					t.Error("the listener did not stop")
				}
			})
			address := listener.Addr().String()
			if _, err = call(t, s.client, "https://"+address, "/v1/execute", envelope()); err != nil {
				t.Fatalf("ordinary client before the records: %v", err)
			}
			s.client.CloseIdleConnections()
			time.Sleep(200 * time.Millisecond)
			cert := &s.cert
			if !test.cert {
				cert = nil
			}
			for range 16 {
				keyUpdates(t, s, address, cert)
			}
			// ReadHeaderTimeout is 3s and ReadTimeout and IdleTimeout are 5s.
			began := time.Now()
			for {
				if _, err = call(t, s.newClient(&s.cert), "https://"+address, "/v1/execute", envelope()); err == nil {
					t.Logf("ordinary client served after %v", time.Since(began).Round(100*time.Millisecond))
					return
				}
				if time.Since(began) > 10*time.Second {
					t.Fatalf("connection slots are still held after %v: %v", time.Since(began).Round(time.Second), err)
				}
				time.Sleep(200 * time.Millisecond)
			}
		})
	}
}

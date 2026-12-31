package main

import (
	"crypto/x509"
	"encoding/json"
	"encoding/pem"
	"net/netip"
	"os"
	"regexp"
	"strings"
	"syscall"

	contracts "github.com/egparadise/SaintVision-Invion/packages/contracts-go"
	node "github.com/egparadise/SaintVision-Invion/services/node-agent/runtime"
)

type contribution struct {
	ContributionID             string
	RootVersion, Device, Inode int64
	Source, Endpoint           string
}

var contributionName = regexp.MustCompile("^stc_[0-9A-HJKMNP-TV-Z]{26}$")

func parseContribution(raw []byte) (*contribution, error) {
	if _, err := layoutObject(raw, "contributionId", "rootVersion", "device", "inode", "source", "endpoint"); err != nil {
		return nil, badFixed
	}
	var b contribution
	if json.Unmarshal(raw, &b) != nil || !contributionName.MatchString(b.ContributionID) || b.Source != "/srv/saintvision-contributions/"+b.ContributionID {
		return nil, badFixed
	}
	for _, n := range []int64{b.Device, b.Inode, b.RootVersion} {
		if n < 1 || n > 1<<53-1 {
			return nil, badFixed
		}
	}
	addr, err := netip.ParseAddrPort(strings.TrimPrefix(b.Endpoint, "https://"))
	if err != nil || !addr.Addr().Is4() || addr.Port() == 0 || b.Endpoint != "https://"+addr.String() {
		return nil, badFixed
	}
	return &b, nil
}

func privateContributionMount(data []byte) bool {
	found := false
	for _, line := range strings.Split(string(data), "\n") {
		fields := strings.Fields(line)
		if len(fields) < 6 {
			continue
		}
		if strings.HasPrefix(fields[4], "/contribution/") {
			return false
		}
		if fields[4] != "/contribution" {
			continue
		}
		// A private mount has no shared/master propagation tags.
		if found || len(fields) < 10 || fields[6] != "-" || !strings.Contains(","+fields[5]+",", ",ro,") {
			return false
		}
		found = true
	}
	return found
}

func (v *fixedView) checkContribution(root *os.File, b *contribution) error {
	f, st, err := v.open(root, "contribution", true)
	if err != nil || st.Dev != uint64(b.Device) || st.Ino != uint64(b.Inode) {
		return badFixed
	}
	var fs syscall.Statfs_t
	data, err := os.ReadFile("/proc/self/mountinfo")
	if err != nil || !privateContributionMount(data) || syscall.Fstatfs(int(f.Fd()), &fs) != nil || fs.Flags&1 == 0 {
		return badFixed
	}
	return nil
}

func fixedStorageReader(c node.Config, argv []string) (func() ([]byte, error), error) {
	root, err := os.Open("/")
	if err != nil {
		return nil, badFixed
	}
	defer root.Close()
	var v fixedView
	defer v.close()
	config, err := v.directory(root, "config", 0, 0)
	if err != nil {
		return nil, badFixed
	}
	args, b, err := v.signedLayout(root, config, c, 0)
	if err != nil || b == nil || checkFixedArgs([]byte(strings.Join(argv, "\x00")+"\x00"), c, args) != nil {
		return nil, badFixed
	}
	return b.readPolicy, nil
}

func (b *contribution) readPolicy() ([]byte, error) {
	root, err := os.Open("/")
	if err != nil {
		return nil, errFixedMount
	}
	defer root.Close()
	var v fixedView
	defer v.close()
	if v.checkContribution(root, b) != nil {
		return nil, errFixedMount
	}
	config, err := v.directory(root, "config", 0, 0)
	if err != nil {
		return nil, errPolicyFile
	}
	cert, err := v.read(config, "node-cert.pem", fixedFileRule{0, []uint32{0400, 0440, 0444, 0600, 0640, 0644}, false, 65536})
	if err != nil {
		return nil, errPolicyFile
	}
	block, _ := pem.Decode(cert)
	if block == nil || block.Type != "CERTIFICATE" {
		return nil, errPolicyFile
	}
	leaf, err := x509.ParseCertificate(block.Bytes)
	if err != nil {
		return nil, errPolicyFile
	}
	fingerprint := hashBytes(leaf.Raw)
	dir, err := v.directory(config, "storage-by-cert", 0, 0750)
	if err != nil {
		return nil, errPolicyFile
	}
	raw, err := v.read(dir, fingerprint+".json", fixedFileRule{1000, []uint32{0400}, false, 65536})
	if err != nil {
		return nil, errPolicyFile
	}
	var p contracts.NodeStorageRootConfig
	if json.Unmarshal(raw, &p) != nil {
		return nil, errPolicyJSON
	}
	if p.Channel.Certificate_sha256 != fingerprint {
		return nil, errPolicyCertificate
	}
	if p.Root != "/contribution" || p.Contribution_id != b.ContributionID || p.Root_version != b.RootVersion || p.Channel.Endpoint != b.Endpoint {
		return nil, errPolicyScope
	}
	return raw, nil
}

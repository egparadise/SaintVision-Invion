package main

import (
	"archive/tar"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
)

const dir = "/work"
const home = dir + "/kc"
const base = "http://127.0.0.1:18080"

func must(e error) {
	if e != nil {
		panic(0)
	}
}
func need(ok bool) {
	if !ok {
		panic(0)
	}
}
func random() string {
	b := make([]byte, 24)
	_, e := rand.Read(b)
	must(e)
	return hex.EncodeToString(b)
}
func disk() {
	var fs syscall.Statfs_t
	must(syscall.Statfs(dir, &fs))
	need(fs.Type == 0x01021994)
	b, e := os.ReadFile("/proc/swaps")
	must(e)
	need(len(strings.Split(strings.TrimSpace(string(b)), "\n")) == 1)
	b, e = os.ReadFile("/proc/net/dev")
	must(e)
	lines := strings.Split(strings.TrimSpace(string(b)), "\n")
	need(len(lines) == 3 && strings.TrimSpace(strings.Split(lines[2], ":")[0]) == "lo")
}
func load(pin string) {
	f, e := os.OpenFile(dir+"/plain", os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	must(e)
	h := sha256.New()
	n, e := io.Copy(io.MultiWriter(f, h), io.LimitReader(os.Stdin, 1<<30))
	must(e)
	must(f.Close())
	need(n > 0 && n < 1<<30 && hex.EncodeToString(h.Sum(nil)) == pin)
}
func extract(pin string) {
	f, e := os.Open(dir + "/plain")
	must(e)
	defer f.Close()
	h := sha256.New()
	_, e = io.Copy(h, f)
	must(e)
	need(hex.EncodeToString(h.Sum(nil)) == pin)
	_, e = f.Seek(0, 0)
	must(e)
	must(os.Mkdir(home, 0700))
	entries, e := os.ReadDir("/opt/keycloak")
	must(e)
	for _, x := range entries {
		if x.Name() != "data" {
			must(exec.Command("/bin/cp", "-R", "/opt/keycloak/"+x.Name(), home+"/").Run())
		}
	}
	root := home + "/data"
	must(os.Mkdir(root, 0700))
	r := tar.NewReader(f)
	for {
		m, e := r.Next()
		if e == io.EOF {
			break
		}
		must(e)
		need(filepath.IsLocal(m.Name) && !strings.ContainsAny(m.Name, "\\:"))
		for _, part := range strings.Split(m.Name, "/") {
			need(part != "..")
		}
		p := filepath.Join(root, m.Name)
		switch m.Typeflag {
		case tar.TypeDir:
			must(os.MkdirAll(p, 0700))
		case tar.TypeReg:
			must(os.MkdirAll(filepath.Dir(p), 0700))
			dst, e := os.OpenFile(p, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
			must(e)
			_, e = io.Copy(dst, r)
			must(e)
			must(dst.Close())
		default:
			panic(0)
		}
	}
	info, e := os.Stat(root + "/h2/keycloakdb.mv.db")
	must(e)
	need(info.Mode().IsRegular() && info.Size() > 0)
	must(f.Close())

}

var client = http.Client{Timeout: 10 * time.Second, Transport: &http.Transport{}, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
var token string

func get(path string, dst any) {
	req, e := http.NewRequest("GET", base+path, nil)
	must(e)
	req.Header.Set("Authorization", "Bearer "+token)
	res, e := client.Do(req)
	must(e)
	defer res.Body.Close()
	need(res.StatusCode == 200)
	must(json.NewDecoder(res.Body).Decode(dst))
}
func count(path string) int {
	for i := 0; i < 100000; i += 100 {
		var rows []json.RawMessage
		get(path+"?first="+strconv.Itoa(i)+"&max=100", &rows)
		need(rows != nil && len(rows) <= 100)
		if len(rows) < 100 {
			return i + len(rows)
		}
	}
	panic(0)
}

type row struct {
	Users, Clients, Flows int
	Latest                int64
}

func dbhash() string {
	f, e := os.Open(home + "/data/h2/keycloakdb.mv.db")
	must(e)
	defer f.Close()
	h := sha256.New()
	_, e = io.Copy(h, f)
	must(e)
	return hex.EncodeToString(h.Sum(nil))
}
func exported(realm string) map[string]row {
	const exportFile = dir + "/export.json"
	must(exec.Command(home+"/bin/kc.sh", "export", "--db=dev-file", "--file", exportFile).Run())
	f, e := os.Open(exportFile)
	must(e)
	var all []struct {
		Realm               string
		Users               []struct{ ServiceAccountClientId string }
		Clients             []json.RawMessage
		AuthenticationFlows []struct {
			TopLevel *bool
			Alias    string
		}
	}
	must(json.NewDecoder(f).Decode(&all))
	must(f.Close())
	must(os.Remove(exportFile))
	out := map[string]row{}
	for _, v := range all {
		label := "site"
		if v.Realm == "master" {
			label = "master"
		} else {
			need(v.Realm == realm)
		}
		r := row{Clients: len(v.Clients)}
		for _, flow := range v.AuthenticationFlows {
			// AuthenticationManagementResource.getFlows excludes SAML_ECP_FLOW.
			need(flow.TopLevel != nil && flow.Alias != "")
			if *flow.TopLevel && flow.Alias != "saml ecp" {
				r.Flows++
			}
		}
		for _, u := range v.Users {
			if u.ServiceAccountClientId == "" {
				r.Users++
			}
		}
		out[label] = r
	}
	need(len(all) == 2 && len(out) == 2)
	return out
}
func check(realm string, cut int64, expected map[string]row) {
	user, pw := "offline-"+random(), random()
	cmd := exec.Command(home+"/bin/kc.sh", "bootstrap-admin", "user", "--username", user, "--password:env", "ONCE", "--no-prompt", "--db=dev-file")
	cmd.Env = append(os.Environ(), "ONCE="+pw)
	must(cmd.Run())
	fmt.Println("BOOTSTRAP_OK")
	s := exec.Command(home+"/bin/kc.sh", "start-dev", "--db=dev-file", "--http-host=127.0.0.1", "--http-port=18080", "--hostname="+base, "--cache=local")
	must(s.Start())
	defer func() { s.Process.Signal(syscall.SIGTERM); s.Wait() }()
	ready := false
	for i := 0; i < 180; i++ {
		res, e := client.Get(base + "/realms/master/.well-known/openid-configuration")
		if e == nil {
			res.Body.Close()
			if res.StatusCode == 200 {
				ready = true
				break
			}
		}
		time.Sleep(time.Second)
	}
	need(ready)
	res, e := client.PostForm(base+"/realms/master/protocol/openid-connect/token", url.Values{"grant_type": {"password"}, "client_id": {"admin-cli"}, "username": {user}, "password": {pw}})
	must(e)
	defer res.Body.Close()
	var auth struct {
		Token string `json:"access_token"`
	}
	need(res.StatusCode == 200)
	must(json.NewDecoder(res.Body).Decode(&auth))
	need(auth.Token != "")
	token = auth.Token
	var realms []struct{ Realm string }
	get("/admin/realms?briefRepresentation=true", &realms)
	out := map[string]row{}
	for _, v := range realms {
		name := v.Realm
		need(name == "master" || name == realm)
		label := "site"
		if name == "master" {
			label = "master"
		}
		_, seen := out[label]
		need(!seen)
		prefix := "/admin/realms/" + url.PathEscape(name)
		var r row
		r.Users = -1
		get(prefix+"/users/count", &r.Users)
		if label == "master" {
			r.Users--
		}
		need(r.Users >= 0)
		r.Clients = count(prefix + "/clients")
		var flows []json.RawMessage
		get(prefix+"/authentication/flows", &flows)
		r.Flows = len(flows)
		need(r.Flows > 0 && r.Clients > 0)
		for _, op := range []string{"CREATE", "UPDATE", "DELETE"} {
			for i := 0; ; i += 100 {
				need(i < 1000000)
				var page []struct {
					Time          int64
					OperationType string
				}
				get(prefix+"/admin-events?operationTypes="+op+"&includeRepresentation=false&first="+strconv.Itoa(i)+"&max=100", &page)
				need(page != nil && len(page) <= 100)
				for _, event := range page {
					if event.OperationType == op && event.Time <= cut && event.Time > r.Latest {
						r.Latest = event.Time
					}
				}
				if len(page) < 100 {
					break
				}
			}
		}
		want := expected[label]
		need(want.Users == r.Users && want.Clients == r.Clients && want.Flows == r.Flows)
		out[label] = r
	}
	need(len(out) == 2)
	must(json.NewEncoder(os.Stdout).Encode(out))
}
func main() {
	defer func() {
		if recover() != nil {
			fmt.Fprintln(os.Stderr, "RESTORE_STOP")
			os.Exit(2)
		}
	}()
	syscall.Umask(0077)
	disk()
	switch os.Args[1] {
	case "digest":
		b, e := os.ReadFile("/verify")
		must(e)
		fmt.Printf("%x\n", sha256.Sum256(b))
	case "hold":
		time.Sleep(12 * time.Minute)
	case "load":
		load(os.Args[2])
	case "verify":
		cut, e := strconv.ParseInt(os.Args[4], 10, 64)
		must(e)
		need(cut > 0 && cut < time.Now().UnixMilli())
		extract(os.Args[2])
		fmt.Println("PLAIN_OK")
		must(os.Setenv("HOME", dir))
		must(os.Setenv("JAVA_OPTS_KC_HEAP", "-Xms96m -Xmx512m"))
		first := dbhash()
		expected := exported(os.Args[3])
		fmt.Println("EXPORT_OK", first)
		must(json.NewEncoder(os.Stdout).Encode(expected))
		must(os.RemoveAll(home))
		extract(os.Args[2])
		need(first == dbhash())
		must(os.Remove(dir + "/plain"))
		check(os.Args[3], cut, expected)
	default:
		panic(0)
	}
}

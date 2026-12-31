package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"testing"
)

// server is a KubeiQ that knows two clusters and answers one investigation.
type server struct {
	*httptest.Server
	polls    int
	started  []map[string]any
	report   report
	failWith string
	asked    []string // what was looked up in the cluster, as "resource/namespace/name"
	noLookup bool     // the cluster cannot be asked whether an object exists
}

// In the cluster: three Deployments in "shop", their pods, and one node.
var inCluster = map[string]bool{
	"deployments/shop/payment": true, "deployments/shop/cart": true, "deployments/shop/search": true,
	"pods/shop/payment-7f9c-x": true, "nodes//worker-1": true,
}

func newServer(t *testing.T) *server {
	t.Helper()
	s := &server{}
	mux := http.NewServeMux()
	authed := func(h http.HandlerFunc) http.HandlerFunc {
		return func(w http.ResponseWriter, r *http.Request) {
			if r.Header.Get("Authorization") != "Bearer kiq_good" {
				w.WriteHeader(http.StatusUnauthorized)
				fmt.Fprint(w, `{"detail":"Not signed in"}`)
				return
			}
			h(w, r)
		}
	}
	mux.HandleFunc("GET /api/v1/auth/me", authed(func(w http.ResponseWriter, _ *http.Request) {
		fmt.Fprint(w, `{"username":"dana"}`)
	}))
	mux.HandleFunc("GET /api/v1/clusters", authed(func(w http.ResponseWriter, _ *http.Request) {
		fmt.Fprint(w, `[
		  {"id":"upload:prod/prod","name":"Production","context":"prod","namespace":"shop","status":{"reachable":true,"version":"v1.33.1"}},
		  {"id":"upload:stage/stage","name":"Staging","context":"kind-stage"}]`)
	}))
	mux.HandleFunc("POST /api/v1/investigations", authed(func(w http.ResponseWriter, r *http.Request) {
		var body map[string]any
		_ = json.NewDecoder(r.Body).Decode(&body)
		s.started = append(s.started, body)
		w.WriteHeader(http.StatusAccepted)
		fmt.Fprint(w, `{"id":"inv-1","status":"pending"}`)
	}))
	mux.HandleFunc("GET /api/v1/investigations/inv-1", authed(func(w http.ResponseWriter, _ *http.Request) {
		s.polls++
		inv := investigation{ID: "inv-1", Status: "running", Events: []progress{{Seq: 1, Step: "collect", Status: "completed", Detail: "Read 12 pods"}}}
		if s.polls > 1 {
			inv.Events = append(inv.Events, progress{Seq: 2, Step: "detect", Status: "completed", Detail: "1 problem\x1b[31m found"})
			inv.Status = "completed"
			inv.Report = &s.report
			if s.failWith != "" {
				inv.Status, inv.Report, inv.Error = "failed", nil, s.failWith
			}
		}
		_ = json.NewEncoder(w).Encode(inv)
	}))
	mux.HandleFunc("GET /api/v1/manager/object", authed(func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query()
		key := q.Get("resource") + "/" + q.Get("namespace") + "/" + q.Get("name")
		s.asked = append(s.asked, key)
		switch {
		case s.noLookup:
			w.WriteHeader(http.StatusBadGateway)
			fmt.Fprint(w, `{"detail":"The cluster did not answer\u001b[2J"}`)
		case inCluster[key]:
			fmt.Fprint(w, `{"object":{}}`)
		default:
			w.WriteHeader(http.StatusNotFound)
			fmt.Fprint(w, `{"detail":"Not found in the cluster"}`)
		}
	}))
	mux.HandleFunc("GET /api/v1/manager/search", authed(func(w http.ResponseWriter, r *http.Request) {
		s.asked = append(s.asked, "search/"+r.URL.Query().Get("q"))
		hits := []map[string]any{}
		for key := range inCluster {
			parts := strings.Split(key, "/")
			if strings.Contains(parts[2], r.URL.Query().Get("q")) {
				hits = append(hits, map[string]any{"kind": "Deployment", "namespace": parts[1], "name": parts[2]})
			}
		}
		_ = json.NewEncoder(w).Encode(hits)
	}))
	s.Server = httptest.NewServer(mux)
	t.Cleanup(s.Close)
	s.report = report{
		ClusterID: "upload:prod/prod",
		Diagnoses: []diagnosis{
			{
				IncidentID: "Deployment/shop/payment", Workload: "Deployment/shop/payment", Severity: "critical",
				RootCause: "Environment variable DATABASE_URL is missing", Explanation: "The container exits at start.",
				Commands: []string{"kubectl set env deployment/payment DATABASE_URL=<database-url> -n shop"},
				Verify:   []string{"kubectl rollout status deployment/payment -n shop"},
				Proof:    []proof{{Title: "Log", Ref: "Pod/shop/payment-7f9c-x", Container: "app", Text: "KeyError: 'DATABASE_URL'\x1b]0;owned\x07"}},
				Affected: []string{"Pod/shop/payment-7f9c-x"}, Confidence: 92, Source: "rules",
			},
			{IncidentID: "Deployment/shop/cart", Workload: "Deployment/shop/cart", Severity: "warning", RootCause: "Readiness probe fails", Confidence: 70, Source: "ai", Model: "gpt-x"},
		},
	}
	return s
}

type run struct {
	out, err bytes.Buffer
	code     int
	app      *app
}

func (s *server) cli(t *testing.T, env map[string]string, args ...string) *run {
	t.Helper()
	dir := t.TempDir()
	return cliIn(t, dir, withServer(env, s), nil, args...)
}

func withServer(env map[string]string, s *server) map[string]string {
	all := map[string]string{"KUBEIQ_URL": s.URL, "KUBEIQ_TOKEN": "kiq_good", "KUBECONFIG": "/nonexistent"}
	for k, v := range env {
		all[k] = v
	}
	return all
}

func cliIn(t *testing.T, dir string, env map[string]string, r runner, args ...string) *run {
	t.Helper()
	result := &run{}
	result.app = &app{
		name: "kubeiq", stdin: strings.NewReader(""), stdout: &result.out, stderr: &result.err,
		env:       func(k string) string { return env[k] },
		configDir: func() (string, error) { return dir, nil },
		runner:    r,
	}
	result.code = result.app.run(context.Background(), args)
	return result
}

func TestDiagnoseOneWorkloadPrintsCauseEvidenceAndFix(t *testing.T) {
	s := newServer(t)
	r := s.cli(t, nil, "diagnose", "deploy/payment", "--cluster", "production")
	if r.code != exitProblems {
		t.Fatalf("exit %d, want %d: %s", r.code, exitProblems, r.err.String())
	}
	out := r.out.String()
	for _, want := range []string{
		"1 problem found (Production, namespace shop)",
		"1. Deployment/shop/payment  [critical]",
		"Root cause: Environment variable DATABASE_URL is missing",
		"- Log, Pod/shop/payment-7f9c-x (app): KeyError: 'DATABASE_URL'",
		"$ kubectl set env deployment/payment DATABASE_URL=<database-url> -n shop",
		"$ kubectl rollout status deployment/payment -n shop",
		"Confidence 92% (rules, no AI model)",
		"Open in KubeiQ: " + s.URL + "/doctor?id=inv-1",
	} {
		if !strings.Contains(out, want) {
			t.Errorf("output lacks %q:\n%s", want, out)
		}
	}
	if strings.Contains(out, "cart") {
		t.Errorf("another workload's problem was shown:\n%s", out)
	}
	// The namespace is the cluster's default one, sent to the server.
	if got := s.started[0]["namespace"]; got != "shop" {
		t.Errorf("namespace sent = %v, want shop", got)
	}
	if !strings.Contains(r.err.String(), "Read 12 pods") {
		t.Errorf("no progress on stderr: %q", r.err.String())
	}
}

func TestTextFromTheClusterCannotDriveTheTerminal(t *testing.T) {
	s := newServer(t)
	r := s.cli(t, nil, "diagnose", "-n", "shop", "--cluster", "Production")
	if strings.ContainsAny(r.out.String()+r.err.String(), "\x1b\x07") {
		t.Fatalf("control characters reached the terminal: %q %q", r.out.String(), r.err.String())
	}
	if !strings.Contains(r.out.String(), "2 problems found") || !strings.Contains(r.out.String(), "(AI model gpt-x)") {
		t.Errorf("unexpected output:\n%s", r.out.String())
	}
}

func TestJSONOutputIsTheReportAndKeepsStderrQuiet(t *testing.T) {
	s := newServer(t)
	r := s.cli(t, nil, "diagnose", "pod/payment-7f9c-x", "-n", "shop", "--cluster", "upload:prod/prod", "-o", "json")
	if r.code != exitProblems {
		t.Fatalf("exit %d: %s", r.code, r.err.String())
	}
	var got struct {
		Healthy   bool        `json:"healthy"`
		Cluster   string      `json:"cluster"`
		URL       string      `json:"url"`
		Diagnoses []diagnosis `json:"diagnoses"`
	}
	if err := json.Unmarshal(r.out.Bytes(), &got); err != nil {
		t.Fatalf("not JSON: %v\n%s", err, r.out.String())
	}
	if got.Healthy || len(got.Diagnoses) != 1 || got.Diagnoses[0].Workload != "Deployment/shop/payment" || got.Cluster != "Production" {
		t.Errorf("unexpected report: %+v", got)
	}
	if r.err.Len() != 0 {
		t.Errorf("stderr is not quiet with -o json: %q", r.err.String())
	}
}

func TestAHealthyResultExitsZero(t *testing.T) {
	s := newServer(t)
	s.report.Diagnoses = nil
	r := s.cli(t, nil, "diagnose", "--cluster", "Production", "-q")
	if r.code != exitOK || !strings.Contains(r.out.String(), "No problems found (Production)") {
		t.Fatalf("exit %d, out %q, err %q", r.code, r.out.String(), r.err.String())
	}
	other := newServer(t)
	r = other.cli(t, nil, "diagnose", "deploy/search", "--cluster", "Production")
	if r.code != exitOK || !strings.Contains(r.out.String(), "2 problems elsewhere in the namespace") {
		t.Fatalf("exit %d, out %q", r.code, r.out.String())
	}
}

func TestANameNothingHasIsNotAHealthyResult(t *testing.T) {
	s := newServer(t)
	cases := []struct {
		args []string
		want string
	}{
		{[]string{"deploy/paymnet"}, "Deployment/paymnet was not found in namespace shop of cluster Production"},
		{[]string{"deploy/payment", "-n", "bank"}, "Deployment/payment was not found in namespace bank"},
		{[]string{"node/worker-9"}, "Node/worker-9 was not found in cluster Production"},
		{[]string{"serach"}, "serach was not found in namespace shop"},
	}
	for _, c := range cases {
		r := s.cli(t, nil, append([]string{"diagnose", "--cluster", "Production", "-q"}, c.args...)...)
		if r.code != exitError || !strings.Contains(r.err.String(), c.want) {
			t.Errorf("%v: exit %d, stderr %q, want %q", c.args, r.code, r.err.String(), c.want)
		}
		if strings.Contains(r.out.String(), "No problems found") {
			t.Errorf("%v: a typing mistake was called healthy: %q", c.args, r.out.String())
		}
	}
	// What exists and is fine is still a clean result, by kind and by name alone.
	for _, args := range [][]string{{"deploy/search"}, {"search"}, {"node/worker-1"}} {
		r := s.cli(t, nil, append([]string{"diagnose", "--cluster", "Production", "-q"}, args...)...)
		if r.code != exitOK || !strings.Contains(r.out.String(), "No problems found for") {
			t.Errorf("%v: exit %d, out %q, err %q", args, r.code, r.out.String(), r.err.String())
		}
	}
	// A problem was found: nothing more is asked of the cluster.
	s.asked = nil
	if r := s.cli(t, nil, "diagnose", "deploy/payment", "--cluster", "Production", "-q"); r.code != exitProblems || len(s.asked) != 0 {
		t.Errorf("exit %d, looked up %v", r.code, s.asked)
	}
	// When the cluster cannot be asked, that is said, and it is not a clean result either.
	s.noLookup = true
	r := s.cli(t, nil, "diagnose", "deploy/search", "--cluster", "Production", "-q")
	if r.code != exitError || !strings.Contains(r.err.String(), "could not check that it exists: The cluster did not answer") {
		t.Errorf("exit %d, stderr %q", r.code, r.err.String())
	}
	if strings.ContainsAny(r.err.String(), "\x1b") {
		t.Errorf("the server's words drove the terminal: %q", r.err.String())
	}
}

func TestWhatCouldNotBeReadIsNotAHealthyResult(t *testing.T) {
	s := newServer(t)
	s.report.Diagnoses = nil
	s.report.Gaps = []gap{{Collector: "events", Error: "forbidden"}}
	r := s.cli(t, nil, "diagnose", "--cluster", "Production", "-q")
	out := r.out.String()
	if r.code != exitError || strings.Contains(out, "No problems found") {
		t.Fatalf("exit %d, out %q", r.code, out)
	}
	for _, want := range []string{"Nothing found in what KubeiQ could read (Production)", "Could not read events: forbidden"} {
		if !strings.Contains(out, want) {
			t.Errorf("output lacks %q:\n%s", want, out)
		}
	}
	if !strings.Contains(r.err.String(), "could not read 1 part of the cluster, so this is not a clean result") {
		t.Errorf("stderr %q", r.err.String())
	}
	r = s.cli(t, nil, "diagnose", "--cluster", "Production", "-o", "json")
	var got struct {
		Healthy bool  `json:"healthy"`
		Gaps    []gap `json:"gaps"`
	}
	if err := json.Unmarshal(r.out.Bytes(), &got); err != nil || got.Healthy || len(got.Gaps) != 1 || r.code != exitError {
		t.Errorf("exit %d, %+v, %v", r.code, got, err)
	}
	// With a problem found, the exit code says so; the gap is still printed.
	other := newServer(t)
	other.report.Gaps = s.report.Gaps
	r = other.cli(t, nil, "diagnose", "--cluster", "Production", "-q")
	if r.code != exitProblems || !strings.Contains(r.out.String(), "Could not read events") {
		t.Errorf("exit %d, out %q", r.code, r.out.String())
	}
}

func TestCleanRemovesWhatReordersOrDrivesTheScreen(t *testing.T) {
	for _, text := range []string{"a\u009bb", "a\u0085b", "a\u202eb", "a\u2066b\u2069", "a\u200fb", "a\x1b[31mb\x07"} {
		if got := oneLine(text); strings.ContainsAny(got, "\u009b\u0085\u202e\u2066\u2069\u200f\x1b\x07") {
			t.Errorf("%q became %q", text, got)
		}
	}
	if got := oneLine("café  ünï\tcode 日本"); got != "café ünï code 日本" {
		t.Errorf("ordinary text was changed: %q", got)
	}
	s := newServer(t)
	s.report.Diagnoses[0].Severity = "critical\x1b[2J\u202e"
	s.failWith = ""
	r := s.cli(t, nil, "diagnose", "--cluster", "Production", "-q")
	if strings.ContainsAny(r.out.String(), "\x1b\u202e") {
		t.Errorf("the severity drove the terminal: %q", r.out.String())
	}
	s.failWith = "boom\x1b]0;owned\x07"
	r = s.cli(t, nil, "diagnose", "--cluster", "Production", "-q")
	if r.code != exitError || strings.ContainsAny(r.err.String(), "\x1b\x07") {
		t.Errorf("exit %d, the failure text drove the terminal: %q", r.code, r.err.String())
	}
}

func TestASavedTokenGoesOnlyToTheServerItWasSavedFor(t *testing.T) {
	s := newServer(t)
	dir := t.TempDir()
	file := filepath.Join(t.TempDir(), "token")
	if err := os.WriteFile(file, []byte("kiq_good\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if r := cliIn(t, dir, map[string]string{}, nil, "login", "--url", s.URL, "--token-file", file); r.code != exitOK {
		t.Fatalf("login: exit %d, %q", r.code, r.err.String())
	}
	var seen string
	other := httptest.NewServer(http.HandlerFunc(func(_ http.ResponseWriter, r *http.Request) { seen = r.Header.Get("Authorization") }))
	defer other.Close()
	r := cliIn(t, dir, map[string]string{"KUBEIQ_URL": other.URL}, nil, "clusters")
	if r.code != exitError || seen != "" || !strings.Contains(r.err.String(), "your saved login is for "+s.URL) {
		t.Fatalf("exit %d, token seen by the other server: %q, stderr %q", r.code, seen, r.err.String())
	}
	// The same server, written with a trailing slash, and a token given for the other one, work.
	if r := cliIn(t, dir, map[string]string{"KUBEIQ_URL": s.URL + "/"}, nil, "clusters"); r.code != exitOK {
		t.Errorf("same server: exit %d, %q", r.code, r.err.String())
	}
	if r := cliIn(t, dir, map[string]string{"KUBEIQ_URL": other.URL, "KUBEIQ_TOKEN": "kiq_other"}, nil, "clusters"); seen != "Bearer kiq_other" {
		t.Errorf("exit %d, the other server saw %q", r.code, seen)
	}
}

func TestFailuresExitTwoAndSayWhy(t *testing.T) {
	s := newServer(t)
	cases := []struct {
		name string
		env  map[string]string
		args []string
		want string
	}{
		{"wrong token", map[string]string{"KUBEIQ_TOKEN": "bad"}, []string{"diagnose"}, "refused the token"},
		{"which cluster", nil, []string{"diagnose"}, "which cluster? Add --cluster with one of: Production, Staging"},
		{"unknown cluster", nil, []string{"diagnose", "--cluster", "nope"}, `no cluster called "nope"`},
		{"unknown kind", nil, []string{"diagnose", "widget/x", "--cluster", "Production"}, "is not a kind KubeiQ diagnoses"},
		{"bad output", nil, []string{"diagnose", "-o", "yaml"}, "-o is text or json"},
		{"unknown command", nil, []string{"explode"}, `unknown command "explode"`},
		{"server gone", map[string]string{"KUBEIQ_URL": "http://127.0.0.1:1"}, []string{"clusters"}, "cannot reach KubeiQ at http://127.0.0.1:1"},
		{"not connected", map[string]string{"KUBEIQ_URL": "", "KUBEIQ_TOKEN": ""}, []string{"clusters"}, "not connected to a KubeiQ server"},
	}
	for _, c := range cases {
		r := s.cli(t, c.env, c.args...)
		if r.code != exitError || !strings.Contains(r.err.String(), c.want) {
			t.Errorf("%s: exit %d, stderr %q, want %q", c.name, r.code, r.err.String(), c.want)
		}
		if strings.Contains(r.err.String(), "kiq_good") {
			t.Errorf("%s: the token was printed", c.name)
		}
	}
	s.failWith = "The cluster did not answer"
	if r := s.cli(t, nil, "diagnose", "--cluster", "Production"); r.code != exitError || !strings.Contains(r.err.String(), "the investigation failed: The cluster did not answer") {
		t.Errorf("failed investigation: exit %d, %q", r.code, r.err.String())
	}
}

func TestTheCurrentKubectlContextPicksTheCluster(t *testing.T) {
	s := newServer(t)
	kubeconfig := filepath.Join(t.TempDir(), "config")
	if err := os.WriteFile(kubeconfig, []byte("apiVersion: v1\nclusters: []\ncurrent-context: \"kind-stage\"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	r := s.cli(t, map[string]string{"KUBECONFIG": kubeconfig}, "diagnose", "-q")
	if r.code != exitProblems || s.started[0]["cluster_id"] != "upload:stage/stage" {
		t.Fatalf("exit %d, started %v, err %q", r.code, s.started, r.err.String())
	}
}

func TestTargets(t *testing.T) {
	cases := []struct {
		text, ref, namespace string
		want                 bool
	}{
		{"deploy/api", "Deployment/shop/api", "shop", true},
		{"deployment.apps/api", "Deployment/shop/api", "shop", true},
		{"deploy/api", "Deployment/billing/api", "shop", false},
		{"deploy/api", "StatefulSet/shop/api", "shop", false},
		{"api", "StatefulSet/shop/api", "shop", true},
		{"node/worker-1", "Node/worker-1", "", true},
		{"deploy/api", "Deployment/shop/api-gateway", "shop", false},
	}
	for _, c := range cases {
		target, err := parseTarget(c.text)
		if err != nil {
			t.Fatalf("%s: %v", c.text, err)
		}
		if got := target.is(c.ref, c.namespace); got != c.want {
			t.Errorf("%s is %s in %q = %v, want %v", c.text, c.ref, c.namespace, got, c.want)
		}
	}
	for _, bad := range []string{"", "deploy/", "deploy/a/b"} {
		if _, err := parseTarget(bad); err == nil {
			t.Errorf("parseTarget(%q) gave no error", bad)
		}
	}
}

func TestLoginSavesTheTokenForItsOwnerOnlyAndLogoutRemovesIt(t *testing.T) {
	s := newServer(t)
	dir := t.TempDir()
	tokenFile := filepath.Join(t.TempDir(), "token")
	if err := os.WriteFile(tokenFile, []byte("kiq_good\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	env := map[string]string{"KUBECONFIG": "/nonexistent"}
	r := cliIn(t, dir, env, nil, "login", "--url", s.URL+"/", "--token-file", tokenFile)
	if r.code != exitOK || !strings.Contains(r.out.String(), "Signed in to "+s.URL+" as dana") {
		t.Fatalf("exit %d, out %q, err %q", r.code, r.out.String(), r.err.String())
	}
	path := filepath.Join(dir, "config.json")
	info, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	if runtime.GOOS != "windows" && info.Mode().Perm() != 0o600 {
		t.Errorf("config is %v, want 0600", info.Mode().Perm())
	}
	if r := cliIn(t, dir, env, nil, "clusters"); r.code != exitOK || !strings.Contains(r.out.String(), "Production  connected  v1.33.1") {
		t.Errorf("clusters with the saved login: exit %d, %q %q", r.code, r.out.String(), r.err.String())
	}
	bad := filepath.Join(t.TempDir(), "bad")
	_ = os.WriteFile(bad, []byte("nope"), 0o600)
	if r := cliIn(t, t.TempDir(), env, nil, "login", "--url", s.URL, "--token-file", bad); r.code != exitError {
		t.Errorf("a refused token was saved")
	}
	if r := cliIn(t, dir, env, nil, "logout"); r.code != exitOK {
		t.Fatalf("logout: %q", r.err.String())
	}
	if _, err := os.Stat(path); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("the config is still there after logout")
	}
}

func TestATokenIsNeverSentToAnotherHost(t *testing.T) {
	var leaked string
	other := httptest.NewServer(http.HandlerFunc(func(_ http.ResponseWriter, r *http.Request) { leaked = r.Header.Get("Authorization") }))
	defer other.Close()
	redirecting := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, other.URL+r.URL.Path, http.StatusFound)
	}))
	defer redirecting.Close()
	r := cliIn(t, t.TempDir(), map[string]string{"KUBEIQ_URL": redirecting.URL, "KUBEIQ_TOKEN": "kiq_good"}, nil, "clusters")
	if r.code != exitError || leaked != "" {
		t.Fatalf("exit %d, token sent to the other host: %q", r.code, leaked)
	}
}

func TestPlainRemote(t *testing.T) {
	for address, want := range map[string]bool{
		"http://kubeiq.example.com": true, "http://10.0.0.5:3000": true,
		"https://kubeiq.example.com": false, "http://localhost:3900": false, "http://127.0.0.1:3000": false, "http://[::1]:3000": false,
	} {
		if got := plainRemote(address); got != want {
			t.Errorf("plainRemote(%s) = %v, want %v", address, got, want)
		}
	}
}

func TestProgramName(t *testing.T) {
	for arg0, want := range map[string]string{
		"/usr/local/bin/kubeiq": "kubeiq", "kubectl-kubeiq": "kubectl kubeiq", `kubectl-kubeiq.exe`: "kubectl kubeiq",
	} {
		if got := programName(arg0); got != want {
			t.Errorf("programName(%q) = %q, want %q", arg0, got, want)
		}
	}
}

// --- local mode ---------------------------------------------------------------------------

type fakeDocker struct {
	calls   [][]string
	missing bool
	fail    string // a compose subcommand that fails
}

func (f *fakeDocker) run(_ context.Context, dir string, _, _ io.Writer, name string, args ...string) error {
	f.calls = append(f.calls, append([]string{name}, args...))
	if f.fail != "" && len(args) > 5 && args[5] == f.fail {
		return errors.New("exit status 1")
	}
	return nil
}

func (f *fakeDocker) output(_ context.Context, _ string, name string, args ...string) (string, error) {
	if f.missing {
		return "", errors.New("not found")
	}
	return "Docker Compose version v2.40.0", nil
}

func healthyPort(t *testing.T) int {
	t.Helper()
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	server := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/healthz" {
			w.WriteHeader(http.StatusNotFound)
		}
	})}
	go server.Serve(listener) //nolint:errcheck
	t.Cleanup(func() { server.Close() })
	return listener.Addr().(*net.TCPAddr).Port
}

func TestLocalStartWritesAPrivateInstallAndStartsIt(t *testing.T) {
	dir, kube := t.TempDir(), filepath.Join(t.TempDir(), "kube")
	port := healthyPort(t)
	docker := &fakeDocker{}
	r := cliIn(t, dir, nil, docker, "local", "start", "--port", strconv.Itoa(port), "--version", "v0.7.0", "--kubeconfig-dir", kube)
	if r.code != exitOK {
		t.Fatalf("exit %d: %s", r.code, r.err.String())
	}
	if !strings.Contains(r.out.String(), fmt.Sprintf("KubeiQ is running at http://localhost:%d", port)) {
		t.Errorf("unexpected output: %s", r.out.String())
	}
	local := filepath.Join(dir, "local")
	state, err := r.app.loadLocal()
	if err != nil || state == nil || state.Version != "0.7.0" || !strings.HasPrefix(state.MasterKey, "kiq-") || len(state.SecretKey) != 64 {
		t.Fatalf("state = %+v, %v", state, err)
	}
	if strings.Contains(r.out.String()+r.err.String(), state.MasterKey) {
		t.Errorf("start printed the master key")
	}
	if runtime.GOOS != "windows" {
		for _, name := range []string{"state.json", "backend.env", "compose.env"} {
			info, err := os.Stat(filepath.Join(local, name))
			if err != nil || info.Mode().Perm() != 0o600 {
				t.Errorf("%s: %v %v, want 0600", name, info, err)
			}
		}
	}
	env, _ := os.ReadFile(filepath.Join(local, "compose.env"))
	if !strings.Contains(string(env), "KUBEIQ_VERSION=0.7.0\n") || !strings.Contains(string(env), "KUBECONFIG_DIR='"+kube+"'\n") {
		t.Errorf("compose.env = %q", env)
	}
	compose, _ := os.ReadFile(filepath.Join(local, "compose.yaml"))
	if !strings.Contains(string(compose), `"127.0.0.1:${KUBEIQ_PORT}:80"`) {
		t.Errorf("the local KubeiQ must listen on this machine only")
	}
	if len(docker.calls) != 2 || docker.calls[1][len(docker.calls[1])-3] != "up" || docker.calls[0][3] != composeProject {
		t.Errorf("docker calls = %v", docker.calls)
	}

	// A second start keeps the keys: a new secret key could not read the saved data.
	again := cliIn(t, dir, nil, &fakeDocker{}, "local")
	second, _ := again.app.loadLocal()
	if again.code != exitOK || second.MasterKey != state.MasterKey || second.SecretKey != state.SecretKey || second.Port != port {
		t.Errorf("second start changed the install: %+v (exit %d, %s)", second, again.code, again.err.String())
	}

	// With no login, diagnose and friends talk to the local KubeiQ as its admin.
	conn, err := again.app.connection()
	if err != nil || conn.URL != state.url() || conn.Token != state.MasterKey {
		t.Errorf("connection = %+v, %v", conn.URL, err)
	}
	if p := cliIn(t, dir, nil, &fakeDocker{}, "local", "password"); strings.TrimSpace(p.out.String()) != state.MasterKey {
		t.Errorf("password did not print the key")
	}
	if s := cliIn(t, dir, nil, &fakeDocker{}, "local", "status"); !strings.Contains(s.out.String(), "is running at") {
		t.Errorf("status = %q", s.out.String())
	}
}

func TestLocalRemoveAsksFirstAndDeletesOnlyItsOwnFiles(t *testing.T) {
	dir := t.TempDir()
	port := healthyPort(t)
	cliIn(t, dir, nil, &fakeDocker{}, "local", "--port", strconv.Itoa(port), "--kubeconfig-dir", t.TempDir())
	mine := filepath.Join(dir, "local", "notes.txt")
	_ = os.WriteFile(mine, []byte("keep"), 0o600)

	docker := &fakeDocker{}
	if r := cliIn(t, dir, nil, docker, "local", "remove"); r.code != exitError || !strings.Contains(r.err.String(), "local remove --yes") || len(docker.calls) != 0 {
		t.Fatalf("remove without --yes: exit %d, %q, %v", r.code, r.err.String(), docker.calls)
	}
	r := cliIn(t, dir, nil, docker, "local", "remove", "--yes")
	if r.code != exitOK || !strings.Contains(strings.Join(docker.calls[0], " "), "down --volumes") {
		t.Fatalf("exit %d, %q, %v", r.code, r.err.String(), docker.calls)
	}
	if _, err := os.Stat(mine); err != nil {
		t.Errorf("a file the CLI did not write was deleted")
	}
	if _, err := os.Stat(filepath.Join(dir, "local", "state.json")); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("state.json is still there")
	}
}

func TestLocalSaysWhatIsMissing(t *testing.T) {
	if r := cliIn(t, t.TempDir(), nil, &fakeDocker{missing: true}, "local"); r.code != exitError || !strings.Contains(r.err.String(), "Docker with Compose v2 is needed") {
		t.Errorf("no docker: %d %q", r.code, r.err.String())
	}
	if r := cliIn(t, t.TempDir(), nil, &fakeDocker{}, "local", "stop"); r.code != exitError || !strings.Contains(r.err.String(), "there is no local KubeiQ yet") {
		t.Errorf("stop before start: %d %q", r.code, r.err.String())
	}
	if r := cliIn(t, t.TempDir(), nil, &fakeDocker{}, "local", "start", "--version", "../evil"); r.code != exitError {
		t.Errorf("a bad version was accepted")
	}
	r := cliIn(t, t.TempDir(), nil, &fakeDocker{fail: "up"}, "local", "start", "--kubeconfig-dir", t.TempDir())
	if r.code != exitError || !strings.Contains(r.err.String(), "KubeiQ did not start") {
		t.Errorf("failed start: %d %q", r.code, r.err.String())
	}
}

func TestTheEmbeddedProxyFileIsTheOneTheServerInstallUses(t *testing.T) {
	source, err := os.ReadFile(filepath.Join("..", "deploy", "Caddyfile"))
	if err != nil {
		t.Skip("not in the repository")
	}
	if !bytes.Equal(source, caddyFile) {
		t.Fatal("cli/assets/Caddyfile differs from deploy/Caddyfile: run `make sync-cli`")
	}
}

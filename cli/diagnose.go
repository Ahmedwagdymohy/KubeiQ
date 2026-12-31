package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"text/tabwriter"
	"time"
)

var errHelp = flag.ErrHelp

// kinds maps what people type to the kind KubeiQ names a workload by.
var kinds = map[string]string{
	"deploy": "Deployment", "deployment": "Deployment", "deployments": "Deployment",
	"sts": "StatefulSet", "statefulset": "StatefulSet", "statefulsets": "StatefulSet",
	"ds": "DaemonSet", "daemonset": "DaemonSet", "daemonsets": "DaemonSet",
	"job": "Job", "jobs": "Job",
	"cj": "CronJob", "cronjob": "CronJob", "cronjobs": "CronJob",
	"po": "Pod", "pod": "Pod", "pods": "Pod",
	"svc": "Service", "service": "Service", "services": "Service",
	"ing": "Ingress", "ingress": "Ingress", "ingresses": "Ingress",
	"pvc": "PersistentVolumeClaim", "persistentvolumeclaim": "PersistentVolumeClaim",
	"node": "Node", "nodes": "Node", "no": "Node",
}

// homes says where KubeiQ reads an object of a kind: group, version, resource.
var homes = map[string][3]string{
	"Deployment": {"apps", "v1", "deployments"}, "StatefulSet": {"apps", "v1", "statefulsets"},
	"DaemonSet": {"apps", "v1", "daemonsets"}, "Job": {"batch", "v1", "jobs"},
	"CronJob": {"batch", "v1", "cronjobs"}, "Pod": {"", "v1", "pods"},
	"Service": {"", "v1", "services"}, "Ingress": {"networking.k8s.io", "v1", "ingresses"},
	"PersistentVolumeClaim": {"", "v1", "persistentvolumeclaims"}, "Node": {"", "v1", "nodes"},
}

// notInCluster is the server's answer for an object the cluster does not have. Any other 404
// (an older server, a product turned off) is not proof of anything.
const notInCluster = "Not found in the cluster"

// searchFull is how many objects of one kind a search returns at most.
const searchFull = 8

// exists says whether the cluster has the target. A diagnosis of a name nobody has finds
// nothing, and "no problems" would be a wrong thing to say about a typing mistake.
func (a *app) exists(ctx context.Context, api *client, clusterID string, t target, namespace string) (bool, error) {
	query := url.Values{"cluster_id": {clusterID}}
	if home, ok := homes[t.Kind]; ok {
		query.Set("group", home[0])
		query.Set("version", home[1])
		query.Set("resource", home[2])
		query.Set("name", t.Name)
		if t.Kind != "Node" {
			query.Set("namespace", namespace)
		}
		err := api.do(ctx, "GET", "/manager/object?"+query.Encode(), nil, nil)
		var refused *apiError
		if errors.As(err, &refused) && refused.Status == http.StatusNotFound && refused.Detail == notInCluster {
			return false, nil
		}
		return err == nil, err
	}
	// Only a name: any kind that is called so, in the namespace.
	if len(t.Name) > 100 {
		return false, nil // longer than a search may be, and longer than most kinds allow
	}
	query.Set("q", t.Name)
	var hits []struct {
		Kind      string  `json:"kind"`
		Namespace *string `json:"namespace"`
		Name      string  `json:"name"`
	}
	if err := api.do(ctx, "GET", "/manager/search?"+query.Encode(), nil, &hits); err != nil {
		return false, err
	}
	same := 0
	for _, hit := range hits {
		if hit.Name != t.Name {
			continue
		}
		same++
		if hit.Namespace == nil || namespace == "" || *hit.Namespace == namespace {
			return true, nil
		}
	}
	// So many objects have this name elsewhere that the search may have left this one out.
	return same >= searchFull, nil
}

// target is the object a diagnosis is asked for: "deploy/api", or only "api".
type target struct {
	Kind string // empty: any kind
	Name string
}

func parseTarget(text string) (target, error) {
	kind, name, found := strings.Cut(text, "/")
	if !found {
		if text == "" {
			return target{}, errors.New("the name of the object is empty")
		}
		return target{Name: text}, nil
	}
	full, ok := kinds[strings.ToLower(strings.SplitN(kind, ".", 2)[0])]
	if !ok {
		return target{}, fmt.Errorf("%q is not a kind KubeiQ diagnoses. Use deploy, sts, ds, job, cronjob, pod, svc, ingress, pvc or node", kind)
	}
	if name == "" || strings.Contains(name, "/") {
		return target{}, fmt.Errorf("%q is not kind/name", text)
	}
	return target{Kind: full, Name: name}, nil
}

func (t target) String() string {
	if t.Kind == "" {
		return t.Name
	}
	return t.Kind + "/" + t.Name
}

// is says whether a reference such as "Deployment/shop/api" or "Node/worker-1" is this target.
func (t target) is(ref, namespace string) bool {
	parts := strings.Split(ref, "/")
	if len(parts) < 2 || parts[len(parts)-1] != t.Name {
		return false
	}
	if t.Kind != "" && !strings.EqualFold(parts[0], t.Kind) {
		return false
	}
	return len(parts) == 2 || namespace == "" || parts[1] == namespace
}

// about says whether a diagnosis concerns the target: its workload, or one of the objects it
// lists as affected (the pods of a Deployment, the Service in front of it).
func (t target) about(d diagnosis, namespace string) bool {
	if t.is(d.Workload, namespace) {
		return true
	}
	for _, ref := range d.Affected {
		if t.is(ref, namespace) {
			return true
		}
	}
	return false
}

// parseMixed parses flags that may come before or after the positional arguments, as with kubectl.
func parseMixed(fs *flag.FlagSet, args []string) ([]string, error) {
	var positional []string
	for {
		if err := fs.Parse(args); err != nil {
			return nil, err
		}
		if fs.NArg() == 0 {
			return positional, nil
		}
		positional = append(positional, fs.Arg(0))
		args = fs.Args()[1:]
	}
}

func (a *app) flags(name, usage string) *flag.FlagSet {
	fs := flag.NewFlagSet(name, flag.ContinueOnError)
	fs.SetOutput(a.stderr)
	fs.Usage = func() {
		fmt.Fprintf(a.stderr, "Usage: %s %s\n\n", a.name, usage)
		fs.PrintDefaults()
	}
	return fs
}

func (a *app) client() (*client, error) {
	conn, err := a.connection()
	if err != nil {
		return nil, err
	}
	if plainRemote(conn.URL) {
		fmt.Fprintf(a.stderr, "Warning: %s is not HTTPS, so the token crosses the network unencrypted\n", conn.URL)
	}
	return newClient(conn, a.env("KUBEIQ_CA_BUNDLE"))
}

func (a *app) diagnose(ctx context.Context, args []string) error {
	fs := a.flags("diagnose", "diagnose [kind/name] [-n namespace] [--cluster name] [-o json]")
	var namespace, clusterName, kubeContext, output string
	var timeout time.Duration
	var quiet bool
	fs.StringVar(&namespace, "n", "", "the namespace to look at (default: all you may read; with kind/name: the cluster's default)")
	fs.StringVar(&namespace, "namespace", "", "same as -n")
	fs.StringVar(&clusterName, "cluster", "", "the cluster, by its name or id in KubeiQ")
	fs.StringVar(&kubeContext, "context", "", "the kubeconfig context whose cluster to use (default: the current one)")
	fs.StringVar(&output, "o", "text", "output: text or json")
	fs.StringVar(&output, "output", "text", "same as -o")
	fs.DurationVar(&timeout, "timeout", 5*time.Minute, "how long to wait for the result")
	fs.BoolVar(&quiet, "q", false, "no progress lines")
	positional, err := parseMixed(fs, args)
	if err != nil {
		return err
	}
	if output != "text" && output != "json" {
		return fmt.Errorf("-o is text or json, not %q", output)
	}
	var want *target
	switch len(positional) {
	case 0:
	case 1:
		t, err := parseTarget(positional[0])
		if err != nil {
			return err
		}
		want = &t
	default:
		return errors.New("diagnose takes one object at most, as kind/name")
	}

	api, err := a.client()
	if err != nil {
		return err
	}
	if clusterName == "" {
		clusterName = a.env("KUBEIQ_CLUSTER")
	}
	chosen, err := a.pickCluster(ctx, api, clusterName, kubeContext)
	if err != nil {
		return err
	}
	if want != nil && namespace == "" && want.Kind != "Node" {
		if namespace = chosen.Namespace; namespace == "" {
			namespace = "default"
		}
	}

	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	request := map[string]any{"cluster_id": chosen.ID}
	if namespace != "" {
		request["namespace"] = namespace
	}
	var started investigation
	if err := api.do(ctx, "POST", "/investigations", request, &started); err != nil {
		return err
	}
	progressTo := a.stderr
	if quiet || output == "json" {
		progressTo = io.Discard
	}
	done, err := follow(ctx, api, started.ID, progressTo)
	if err != nil {
		if errors.Is(err, context.DeadlineExceeded) {
			return fmt.Errorf("no result after %s. It keeps running: open it at %s/doctor?id=%s", timeout, api.base, started.ID)
		}
		return err
	}
	if done.Status != "completed" || done.Report == nil {
		reason := done.Error
		if reason == "" {
			reason = "it ended without a result"
		}
		return fmt.Errorf("the investigation failed: %s", reason)
	}

	found := done.Report.Diagnoses
	other := 0
	if want != nil {
		found = nil
		for _, d := range done.Report.Diagnoses {
			if want.about(d, namespace) {
				found = append(found, d)
			}
		}
		other = len(done.Report.Diagnoses) - len(found)
	}
	if want != nil && len(found) == 0 {
		there, err := a.exists(ctx, api, chosen.ID, *want, namespace)
		if err != nil {
			return fmt.Errorf("found nothing about %s, and could not check that it exists: %w", want, err)
		}
		if !there {
			where := "cluster " + chosen.Name
			if namespace != "" {
				where = "namespace " + namespace + " of " + where
			}
			return fmt.Errorf("%s was not found in %s. Check the name, the kind and -n", want, where)
		}
	}
	// What could not be read may hold the problem, so a result with gaps is never a clean one.
	unsure := len(found) == 0 && len(done.Report.Gaps) > 0
	link := fmt.Sprintf("%s/doctor?id=%s", api.base, url.QueryEscape(done.ID))
	if output == "json" {
		shown := *done.Report
		shown.Diagnoses = found
		if shown.Diagnoses == nil {
			shown.Diagnoses = []diagnosis{}
		}
		shown.Healthy = len(found) == 0 && !unsure
		enc := json.NewEncoder(a.stdout)
		enc.SetIndent("", "  ")
		if err := enc.Encode(struct {
			report
			Cluster string `json:"cluster"`
			URL     string `json:"url"`
		}{shown, chosen.Name, link}); err != nil {
			return err
		}
	} else {
		render(a.stdout, chosen.Name, namespace, want, found, other, done.Report, link)
	}
	switch {
	case len(found) > 0:
		return errProblems
	case unsure:
		return fmt.Errorf("KubeiQ could not read %s, so this is not a clean result", count(len(done.Report.Gaps), "part")+" of the cluster")
	}
	return nil
}

// follow waits for an investigation to end and prints each progress step once.
func follow(ctx context.Context, api *client, id string, w io.Writer) (*investigation, error) {
	seen := 0
	wait := 400 * time.Millisecond
	for {
		var inv investigation
		if err := api.do(ctx, "GET", "/investigations/"+url.PathEscape(id), nil, &inv); err != nil {
			return nil, err
		}
		for _, e := range inv.Events {
			if e.Seq <= seen {
				continue
			}
			seen = e.Seq
			if line := progressLine(e); line != "" {
				fmt.Fprintln(w, line)
			}
		}
		if inv.Status == "completed" || inv.Status == "failed" {
			return &inv, nil
		}
		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-time.After(wait):
		}
		if wait < 2*time.Second {
			wait += 200 * time.Millisecond
		}
	}
}

func progressLine(e progress) string {
	if e.Detail == "" {
		return ""
	}
	mark := "  "
	if e.Status == "failed" {
		mark = "! "
	}
	return mark + oneLine(e.Detail)
}

// The C0 and C1 control characters, and the marks that reorder text on screen.
var control = regexp.MustCompile(`[\x00-\x08\x0b-\x1f\x7f\x{80}-\x{9f}\x{61c}\x{200e}\x{200f}\x{202a}-\x{202e}\x{2066}-\x{2069}]`)

// clean removes control characters, so text that came out of a cluster (a log line, an event)
// cannot move the cursor, recolour the terminal or show a command other than the one it is.
func clean(text string) string { return control.ReplaceAllString(text, "") }

func oneLine(text string) string { return strings.Join(strings.Fields(clean(text)), " ") }

func render(w io.Writer, clusterName, namespace string, want *target, found []diagnosis, other int, r *report, link string) {
	where := clusterName
	if namespace != "" {
		where += ", namespace " + namespace
	}
	if len(found) == 0 && len(r.Gaps) > 0 {
		fmt.Fprintf(w, "Nothing found in what KubeiQ could read (%s). It could not read everything\n", where)
	} else if len(found) == 0 {
		if want != nil {
			fmt.Fprintf(w, "No problems found for %s (%s)\n", want, where)
			if other > 0 {
				fmt.Fprintf(w, "%s elsewhere in the namespace: run diagnose -n %s\n", count(other, "problem"), namespace)
			}
		} else {
			fmt.Fprintf(w, "No problems found (%s)\n", where)
		}
	} else {
		fmt.Fprintf(w, "%s found (%s)\n", count(len(found), "problem"), where)
	}
	for i, d := range found {
		fmt.Fprintf(w, "\n%d. %s  [%s]\n", i+1, oneLine(d.Workload), oneLine(d.Severity))
		field(w, "Root cause", d.RootCause)
		field(w, "Why", d.Explanation)
		if len(d.Proof) > 0 {
			fmt.Fprintln(w, "   Evidence")
			for _, p := range d.Proof {
				at := p.Ref
				if p.Container != "" {
					at += " (" + p.Container + ")"
				}
				fmt.Fprintf(w, "     - %s, %s: %s\n", oneLine(p.Title), oneLine(at), oneLine(p.Text))
			}
		} else if len(d.Evidence) > 0 {
			fmt.Fprintln(w, "   Evidence")
			for _, e := range d.Evidence {
				fmt.Fprintf(w, "     - %s\n", oneLine(e))
			}
		}
		if len(d.FixSteps) > 0 || len(d.Commands) > 0 {
			fmt.Fprintln(w, "   Fix")
			for n, step := range d.FixSteps {
				fmt.Fprintf(w, "     %d. %s\n", n+1, oneLine(step))
			}
			for _, c := range d.Commands {
				fmt.Fprintf(w, "     $ %s\n", command(c))
			}
		}
		if len(d.Verify) > 0 {
			fmt.Fprintln(w, "   Check")
			for _, c := range d.Verify {
				fmt.Fprintf(w, "     $ %s\n", command(c))
			}
		}
		by := "rules, no AI model"
		if d.Source == "ai" {
			by = "AI model"
			if d.Model != "" {
				by += " " + oneLine(d.Model)
			}
		}
		fmt.Fprintf(w, "   Confidence %d%% (%s)\n", d.Confidence, by)
		if d.Note != "" {
			field(w, "Note", d.Note)
		}
	}
	for _, g := range r.Gaps {
		fmt.Fprintf(w, "\nCould not read %s: %s\n", oneLine(g.Collector), oneLine(g.Error))
	}
	fmt.Fprintf(w, "\nOpen in KubeiQ: %s\n", link)
}

func field(w io.Writer, label, text string) {
	if text = oneLine(text); text != "" {
		fmt.Fprintf(w, "   %s: %s\n", label, text)
	}
}

// command keeps the line breaks of a multi-line command (a heredoc) under its "$".
func command(text string) string {
	return strings.ReplaceAll(strings.TrimSpace(clean(text)), "\n", "\n       ")
}

func count(n int, word string) string {
	if n == 1 {
		return "1 " + word
	}
	return fmt.Sprintf("%d %ss", n, word)
}

// pickCluster finds the cluster to scan: the one named, the only one, or the one that the
// current kubectl context is called.
func (a *app) pickCluster(ctx context.Context, api *client, name, kubeContext string) (cluster, error) {
	var all []cluster
	if err := api.do(ctx, "GET", "/clusters?check=false", nil, &all); err != nil {
		return cluster{}, err
	}
	if len(all) == 0 {
		return cluster{}, fmt.Errorf("you have no cluster in KubeiQ yet. Add one in Settings, Clusters at %s", api.base)
	}
	match := func(want string) []cluster {
		var hits []cluster
		for _, c := range all {
			if c.ID == want || strings.EqualFold(c.Name, want) || c.Context == want {
				hits = append(hits, c)
			}
		}
		return hits
	}
	if name != "" {
		switch hits := match(name); len(hits) {
		case 1:
			return hits[0], nil
		case 0:
			return cluster{}, fmt.Errorf("no cluster called %q. You can use: %s", name, names(all))
		default:
			return cluster{}, fmt.Errorf("%q fits %d clusters. Use an id: %s", name, len(hits), ids(hits))
		}
	}
	if len(all) == 1 {
		return all[0], nil
	}
	if kubeContext == "" {
		kubeContext = currentContext(a.env)
	}
	if kubeContext != "" {
		if hits := match(kubeContext); len(hits) == 1 {
			return hits[0], nil
		}
	}
	return cluster{}, fmt.Errorf("which cluster? Add --cluster with one of: %s", names(all))
}

func names(all []cluster) string {
	out := make([]string, len(all))
	for i, c := range all {
		out[i] = c.Name
	}
	return strings.Join(out, ", ")
}

func ids(all []cluster) string {
	out := make([]string, len(all))
	for i, c := range all {
		out[i] = c.ID
	}
	return strings.Join(out, ", ")
}

func kubeconfigPath(env func(string) string) string {
	if list := env("KUBECONFIG"); list != "" {
		return filepath.SplitList(list)[0]
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return ""
	}
	return filepath.Join(home, ".kube", "config")
}

var contextLine = regexp.MustCompile(`^current-context:\s*["']?([^"'#\s]+)`)

// currentContext reads the one top-level line it needs from the kubeconfig, without a YAML parser.
func currentContext(env func(string) string) string {
	file, err := os.Open(kubeconfigPath(env))
	if err != nil {
		return ""
	}
	defer file.Close()
	scanner := bufio.NewScanner(file)
	scanner.Buffer(make([]byte, 64<<10), 4<<20) // certificates make long lines
	for scanner.Scan() {
		if m := contextLine.FindStringSubmatch(scanner.Text()); m != nil {
			return m[1]
		}
	}
	return ""
}

func (a *app) clusters(ctx context.Context, args []string) error {
	fs := a.flags("clusters", "clusters [-o json]")
	output := fs.String("o", "text", "output: text or json")
	if _, err := parseMixed(fs, args); err != nil {
		return err
	}
	api, err := a.client()
	if err != nil {
		return err
	}
	var all []cluster
	if err := api.do(ctx, "GET", "/clusters", nil, &all); err != nil {
		return err
	}
	if *output == "json" {
		enc := json.NewEncoder(a.stdout)
		enc.SetIndent("", "  ")
		return enc.Encode(all)
	}
	if len(all) == 0 {
		fmt.Fprintf(a.stdout, "No clusters yet. Add one in Settings, Clusters at %s\n", api.base)
		return nil
	}
	tw := tabwriter.NewWriter(a.stdout, 0, 4, 2, ' ', 0)
	fmt.Fprintln(tw, "NAME\tSTATUS\tVERSION\tID")
	for _, c := range all {
		state, ver := "unknown", ""
		if c.Status != nil {
			ver = c.Status.Version
			if c.Status.Reachable {
				state = "connected"
			} else {
				state = "unreachable"
			}
		}
		fmt.Fprintf(tw, "%s\t%s\t%s\t%s\n", oneLine(c.Name), state, oneLine(ver), oneLine(c.ID))
	}
	return tw.Flush()
}

func (a *app) login(ctx context.Context, args []string) error {
	fs := a.flags("login", "login --url https://kubeiq.example.com [--token-file file]")
	address := fs.String("url", "", "the address of KubeiQ")
	tokenFile := fs.String("token-file", "", "read the API token from this file (\"-\": standard input) instead of asking")
	if _, err := parseMixed(fs, args); err != nil {
		return err
	}
	saved, err := a.loadConfig()
	if err != nil {
		return err
	}
	if *address == "" {
		if *address = a.env("KUBEIQ_URL"); *address == "" {
			*address = saved.URL
		}
	}
	if *address == "" {
		return errors.New("which server? Add --url https://kubeiq.example.com")
	}
	if !strings.Contains(*address, "://") {
		*address = "https://" + *address
	}
	*address = strings.TrimRight(*address, "/")

	var token string
	switch *tokenFile {
	case "":
		fmt.Fprintf(a.stderr, "Create an API token in KubeiQ: Settings, Account, API tokens (%s/settings).\nPaste it here: ", *address)
		token, err = readSecret(a.stdin)
		fmt.Fprintln(a.stderr)
	case "-":
		token, err = readLine(a.stdin)
	default:
		var data []byte
		data, err = os.ReadFile(*tokenFile)
		token = string(data)
	}
	if err != nil {
		return fmt.Errorf("reading the token: %w", err)
	}
	if token = strings.TrimSpace(token); token == "" {
		return errors.New("no token given")
	}

	conn := config{URL: *address, Token: token}
	if plainRemote(conn.URL) {
		fmt.Fprintf(a.stderr, "Warning: %s is not HTTPS, so the token crosses the network unencrypted\n", conn.URL)
	}
	api, err := newClient(conn, a.env("KUBEIQ_CA_BUNDLE"))
	if err != nil {
		return err
	}
	var me struct {
		Username string `json:"username"`
	}
	if err := api.do(ctx, "GET", "/auth/me", nil, &me); err != nil {
		return err
	}
	if err := a.saveConfig(conn); err != nil {
		return err
	}
	fmt.Fprintf(a.stdout, "Signed in to %s as %s\n", conn.URL, oneLine(me.Username))
	return nil
}

func (a *app) logout() error {
	path, err := a.configPath()
	if err != nil {
		return err
	}
	if err := os.Remove(path); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	fmt.Fprintln(a.stdout, "Signed out. The token still exists in KubeiQ: revoke it in Settings, Account")
	return nil
}

func readLine(r io.Reader) (string, error) {
	line, err := bufio.NewReader(io.LimitReader(r, 4096)).ReadString('\n')
	if err != nil && !(errors.Is(err, io.EOF) && line != "") {
		return "", err
	}
	return line, nil
}

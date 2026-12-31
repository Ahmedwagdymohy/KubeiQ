package main

import (
	"context"
	"crypto/rand"
	_ "embed"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"io/fs"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"time"
)

//go:embed assets/compose.yaml
var composeFile []byte

// The same file the server install uses (deploy/Caddyfile; `make sync-cli` copies it here).
//
//go:embed assets/Caddyfile
var caddyFile []byte

const (
	defaultLocalPort = 3900
	composeProject   = "kubeiq-local"
)

// localState is what "local" remembers between runs. The file is readable by its owner only:
// the master key signs you in as the admin of the local KubeiQ.
type localState struct {
	Port      int    `json:"port"`
	Version   string `json:"version"`
	MasterKey string `json:"master_key"`
	SecretKey string `json:"secret_key"`
}

func (s *localState) url() string { return fmt.Sprintf("http://localhost:%d", s.Port) }

// runner starts programs. Tests replace it, so they need no Docker.
type runner interface {
	// run shows the program's output to the user.
	run(ctx context.Context, dir string, stdout, stderr io.Writer, name string, args ...string) error
	// output returns what the program printed.
	output(ctx context.Context, dir string, name string, args ...string) (string, error)
}

type execRunner struct{}

func (execRunner) run(ctx context.Context, dir string, stdout, stderr io.Writer, name string, args ...string) error {
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Dir, cmd.Stdout, cmd.Stderr = dir, stdout, stderr
	return cmd.Run()
}

func (execRunner) output(ctx context.Context, dir string, name string, args ...string) (string, error) {
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Dir = dir
	out, err := cmd.Output()
	return string(out), err
}

func (a *app) localDir() (string, error) {
	dir, err := a.configDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(dir, "local"), nil
}

// loadLocal returns nil when "local start" has never run here.
func (a *app) loadLocal() (*localState, error) {
	dir, err := a.localDir()
	if err != nil {
		return nil, err
	}
	data, err := os.ReadFile(filepath.Join(dir, "state.json"))
	if errors.Is(err, fs.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var s localState
	if err := json.Unmarshal(data, &s); err != nil || s.Port == 0 || s.MasterKey == "" {
		return nil, fmt.Errorf("%s is damaged. Run \"%s local remove\" and start again", filepath.Join(dir, "state.json"), a.name)
	}
	return &s, nil
}

func randomKey(prefix string, bytes int) (string, error) {
	raw := make([]byte, bytes)
	if _, err := rand.Read(raw); err != nil {
		return "", err
	}
	return prefix + hex.EncodeToString(raw), nil
}

var imageTag = regexp.MustCompile(`^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$`)

// defaultImageVersion is the release this CLI was built for; a development build follows main.
func defaultImageVersion() string {
	if version == "dev" || !imageTag.MatchString(version) {
		return "main"
	}
	return strings.TrimPrefix(version, "v")
}

func (a *app) local(ctx context.Context, args []string) error {
	command := "start"
	if len(args) > 0 && !strings.HasPrefix(args[0], "-") {
		command, args = args[0], args[1:]
	}
	switch command {
	case "start":
		return a.localStart(ctx, args)
	case "stop":
		return a.localCompose(ctx, "stop")
	case "status":
		return a.localStatus(ctx)
	case "password":
		return a.localPassword()
	case "remove":
		return a.localRemove(ctx, args)
	default:
		return fmt.Errorf("local %s is not a command. Use start, stop, status, password or remove", command)
	}
}

func (a *app) compose(ctx context.Context, dir string, args ...string) error {
	full := append([]string{"compose", "--project-name", composeProject, "--env-file", "compose.env"}, args...)
	return a.runner.run(ctx, dir, a.stderr, a.stderr, "docker", full...)
}

func (a *app) needDocker(ctx context.Context) error {
	if _, err := a.runner.output(ctx, "", "docker", "compose", "version"); err != nil {
		return errors.New("Docker with Compose v2 is needed for local mode (docker compose). Install Docker Desktop, OrbStack, Colima or Docker Engine and start it")
	}
	return nil
}

func (a *app) localStart(ctx context.Context, args []string) error {
	fs := a.flags("local start", "local start [--port 3900] [--version 0.7.0] [--kubeconfig-dir ~/.kube]")
	port := fs.Int("port", 0, fmt.Sprintf("the port on this machine (default %d)", defaultLocalPort))
	tag := fs.String("version", "", "the KubeiQ release to run (default: the one this CLI was built for)")
	kubeDir := fs.String("kubeconfig-dir", "", "the folder with your kubeconfig, shared read-only (default ~/.kube)")
	if _, err := parseMixed(fs, args); err != nil {
		return err
	}
	if err := a.needDocker(ctx); err != nil {
		return err
	}
	dir, err := a.localDir()
	if err != nil {
		return err
	}
	state, err := a.loadLocal()
	if err != nil {
		return err
	}
	if state == nil {
		state = &localState{Port: defaultLocalPort, Version: defaultImageVersion()}
		if state.MasterKey, err = randomKey("kiq-", 24); err != nil {
			return err
		}
		// Encrypts what you save in Settings. It never changes: a new one could not read the old data.
		if state.SecretKey, err = randomKey("", 32); err != nil {
			return err
		}
	}
	if *port != 0 {
		state.Port = *port
	}
	if state.Port < 1 || state.Port > 65535 {
		return fmt.Errorf("--port %d is not a port", state.Port)
	}
	if *tag != "" {
		if !imageTag.MatchString(*tag) {
			return fmt.Errorf("--version %q is not a release like 0.7.0", *tag)
		}
		state.Version = strings.TrimPrefix(*tag, "v")
	}
	if *kubeDir == "" {
		home, err := os.UserHomeDir()
		if err != nil {
			return fmt.Errorf("cannot find your home folder (use --kubeconfig-dir): %w", err)
		}
		*kubeDir = filepath.Join(home, ".kube")
	}
	if *kubeDir, err = filepath.Abs(*kubeDir); err != nil {
		return err
	}
	// Created here so Docker does not create it owned by root, which would stop kubectl and
	// kind from writing their kubeconfig later.
	if err := os.MkdirAll(*kubeDir, 0o700); err != nil {
		return err
	}

	uid, gid := os.Getuid(), os.Getgid()
	if uid < 0 { // Windows: Docker Desktop shares files readable to any container user
		uid, gid = 10001, 10001
	}
	data, err := json.MarshalIndent(state, "", "  ")
	if err != nil {
		return err
	}
	if strings.ContainsAny(*kubeDir, "'\n") {
		return fmt.Errorf("--kubeconfig-dir %q has a quote or a line break in it, which Docker Compose cannot take", *kubeDir)
	}
	// Single quotes: Compose takes the path as it is, spaces and $ included.
	composeEnv := fmt.Sprintf("KUBEIQ_PORT=%d\nKUBEIQ_VERSION=%s\nKUBEIQ_UID=%d\nKUBEIQ_GID=%d\nKUBECONFIG_DIR='%s'\n",
		state.Port, state.Version, uid, gid, *kubeDir)
	backendEnv := fmt.Sprintf("KUBEIQ_MASTER_KEY=%s\nKUBEIQ_SECRET_KEY=%s\n", state.MasterKey, state.SecretKey)
	for name, content := range map[string][]byte{
		"state.json":   append(data, '\n'),
		"compose.yaml": composeFile,
		"Caddyfile":    caddyFile,
		"compose.env":  []byte(composeEnv),
		"backend.env":  []byte(backendEnv),
	} {
		if err := writePrivate(filepath.Join(dir, name), content); err != nil {
			return err
		}
	}
	// The proxy runs as another user and must read its configuration.
	if err := os.Chmod(filepath.Join(dir, "Caddyfile"), 0o644); err != nil {
		return err
	}

	fmt.Fprintf(a.stderr, "Starting KubeiQ %s on this machine (preview). The first start downloads its images\n", state.Version)
	// The data volume is created owned by root; the API runs as you.
	owner := strconv.Itoa(uid) + ":" + strconv.Itoa(gid)
	if err := a.compose(ctx, dir, "run", "--rm", "-T", "--no-deps", "--user", "0", "--entrypoint", "chown", "backend", "-R", owner, "/data"); err != nil {
		return fmt.Errorf("could not prepare KubeiQ (is Docker running, and can it pull from ghcr.io?): %w", err)
	}
	if err := a.compose(ctx, dir, "up", "--detach", "--remove-orphans"); err != nil {
		return fmt.Errorf("KubeiQ did not start. See why: docker compose --project-name %s logs backend", composeProject)
	}
	if err := waitHealthy(ctx, state.url(), 3*time.Minute); err != nil {
		return fmt.Errorf("KubeiQ started but does not answer at %s: %w. See why: docker compose --project-name %s logs", state.url(), err, composeProject)
	}
	fmt.Fprintf(a.stdout, `KubeiQ is running at %[1]s

  Sign in     user "admin"; the password: %[2]s local password
  Diagnose    %[2]s diagnose
  Stop        %[2]s local stop

The clusters of your kubeconfig are in Settings, Clusters. Add one to a project to scan it.
`, state.url(), a.name)
	if runtime.GOOS == "linux" {
		fmt.Fprintln(a.stdout, "A kind or minikube cluster on this machine may need its Docker network linked: see the guide")
	}
	return nil
}

// waitHealthy asks /healthz until the API answers.
func waitHealthy(ctx context.Context, base string, limit time.Duration) error {
	ctx, cancel := context.WithTimeout(ctx, limit)
	defer cancel()
	client := &http.Client{Timeout: 3 * time.Second}
	for {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, base+"/healthz", nil)
		if err != nil {
			return err
		}
		if resp, err := client.Do(req); err == nil {
			resp.Body.Close()
			if resp.StatusCode == http.StatusOK {
				return nil
			}
		}
		select {
		case <-ctx.Done():
			return errors.New("no answer in time")
		case <-time.After(2 * time.Second):
		}
	}
}

// started returns the local install, or an error that says how to make one.
func (a *app) started() (*localState, string, error) {
	state, err := a.loadLocal()
	if err != nil {
		return nil, "", err
	}
	if state == nil {
		return nil, "", fmt.Errorf("there is no local KubeiQ yet. Start one with \"%s local\"", a.name)
	}
	dir, err := a.localDir()
	return state, dir, err
}

func (a *app) localCompose(ctx context.Context, args ...string) error {
	_, dir, err := a.started()
	if err != nil {
		return err
	}
	if err := a.needDocker(ctx); err != nil {
		return err
	}
	return a.compose(ctx, dir, args...)
}

func (a *app) localStatus(ctx context.Context) error {
	state, _, err := a.started()
	if err != nil {
		return err
	}
	if err := waitHealthy(ctx, state.url(), 4*time.Second); err != nil {
		fmt.Fprintf(a.stdout, "KubeiQ %s is not running. Start it with \"%s local\"\n", state.Version, a.name)
		return nil
	}
	fmt.Fprintf(a.stdout, "KubeiQ %s is running at %s\n", state.Version, state.url())
	return nil
}

// localPassword prints the admin password of the local KubeiQ. Only on request: it is a secret.
func (a *app) localPassword() error {
	state, _, err := a.started()
	if err != nil {
		return err
	}
	fmt.Fprintln(a.stdout, state.MasterKey)
	return nil
}

func (a *app) localRemove(ctx context.Context, args []string) error {
	fs := flag.NewFlagSet("local remove", flag.ContinueOnError)
	fs.SetOutput(a.stderr)
	yes := fs.Bool("yes", false, "also delete its data: investigations, settings, saved keys")
	if err := fs.Parse(args); err != nil {
		return err
	}
	_, dir, err := a.started()
	if err != nil {
		return err
	}
	if !*yes {
		return fmt.Errorf("this deletes the local KubeiQ and all its data. To go ahead: %s local remove --yes", a.name)
	}
	if err := a.needDocker(ctx); err != nil {
		return err
	}
	if err := a.compose(ctx, dir, "down", "--volumes", "--remove-orphans"); err != nil {
		return err
	}
	// Only the files this command wrote, then the folder if nothing else is in it.
	for _, name := range []string{"state.json", "compose.yaml", "Caddyfile", "compose.env", "backend.env"} {
		if err := os.Remove(filepath.Join(dir, name)); err != nil && !errors.Is(err, os.ErrNotExist) {
			return err
		}
	}
	_ = os.Remove(dir)
	fmt.Fprintln(a.stdout, "The local KubeiQ and its data are removed")
	return nil
}

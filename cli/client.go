package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"
)

// maxBody bounds what is read from the server: a report is far smaller.
const maxBody = 32 << 20

type client struct {
	base  string
	token string
	http  *http.Client
}

// apiError is a refusal by the server, with its own words.
type apiError struct {
	Status int
	Detail string
}

func (e *apiError) Error() string {
	switch e.Status {
	case http.StatusUnauthorized:
		return "the server refused the token. Sign in again with \"login\""
	case http.StatusPaymentRequired:
		return "the plan of this KubeiQ does not allow it: " + e.Detail
	}
	if e.Detail != "" {
		return e.Detail
	}
	return fmt.Sprintf("the server answered %d", e.Status)
}

func newClient(c config, caBundle string) (*client, error) {
	u, err := url.Parse(c.URL)
	if err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Host == "" {
		return nil, fmt.Errorf("%q is not an address like https://kubeiq.example.com", c.URL)
	}
	transport := http.DefaultTransport.(*http.Transport).Clone()
	if caBundle != "" {
		pem, err := os.ReadFile(caBundle)
		if err != nil {
			return nil, fmt.Errorf("KUBEIQ_CA_BUNDLE: %w", err)
		}
		pool, err := x509.SystemCertPool()
		if err != nil || pool == nil {
			pool = x509.NewCertPool()
		}
		if !pool.AppendCertsFromPEM(pem) {
			return nil, fmt.Errorf("KUBEIQ_CA_BUNDLE: no certificate found in %s", caBundle)
		}
		transport.TLSClientConfig = &tls.Config{RootCAs: pool, MinVersion: tls.VersionTLS12}
	}
	return &client{
		base:  strings.TrimRight(c.URL, "/"),
		token: c.Token,
		http: &http.Client{
			Transport: transport,
			Timeout:   60 * time.Second,
			// A redirect to another host must never carry the token along.
			CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
		},
	}, nil
}

// plainRemote says whether the token would cross a network unencrypted.
func plainRemote(address string) bool {
	u, err := url.Parse(address)
	if err != nil || u.Scheme != "http" {
		return false
	}
	host := u.Hostname()
	if host == "localhost" {
		return false
	}
	ip := net.ParseIP(host)
	return ip == nil || !ip.IsLoopback()
}

func (c *client) do(ctx context.Context, method, path string, body, out any) error {
	var payload io.Reader
	if body != nil {
		data, err := json.Marshal(body)
		if err != nil {
			return err
		}
		payload = bytes.NewReader(data)
	}
	req, err := http.NewRequestWithContext(ctx, method, c.base+"/api/v1"+path, payload)
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "Bearer "+c.token)
	req.Header.Set("Accept", "application/json")
	req.Header.Set("User-Agent", "kubeiq-cli/"+version)
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := c.http.Do(req)
	if err != nil {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		var urlErr *url.Error
		if errors.As(err, &urlErr) {
			err = urlErr.Err // without the URL, which the next line names
		}
		return fmt.Errorf("cannot reach KubeiQ at %s: %w", c.base, err)
	}
	defer resp.Body.Close()
	data, err := io.ReadAll(io.LimitReader(resp.Body, maxBody))
	if err != nil {
		return fmt.Errorf("reading the answer of %s: %w", c.base, err)
	}
	if resp.StatusCode >= 300 {
		return &apiError{Status: resp.StatusCode, Detail: detail(data)}
	}
	if out == nil || len(data) == 0 {
		return nil
	}
	if err := json.Unmarshal(data, out); err != nil {
		return fmt.Errorf("%s did not answer like a KubeiQ server (is the address right?)", c.base)
	}
	return nil
}

// detail takes the message out of FastAPI's {"detail": ...}, which is text or a list of fields.
func detail(data []byte) string {
	var body struct {
		Detail json.RawMessage `json:"detail"`
	}
	if json.Unmarshal(data, &body) != nil || len(body.Detail) == 0 {
		return ""
	}
	var text string
	if json.Unmarshal(body.Detail, &text) == nil {
		return text
	}
	var fields []struct {
		Msg string `json:"msg"`
	}
	if json.Unmarshal(body.Detail, &fields) == nil && len(fields) > 0 {
		return fields[0].Msg
	}
	return ""
}

// The parts of the API's answers that the CLI shows. Unknown fields are ignored, so a newer
// server keeps working.

type cluster struct {
	ID        string `json:"id"`
	Name      string `json:"name"`
	Context   string `json:"context"`
	Method    string `json:"method"`
	Namespace string `json:"namespace"`
	IsDefault bool   `json:"is_default"`
	Login     string `json:"login"`
	Status    *struct {
		Reachable bool   `json:"reachable"`
		Version   string `json:"version"`
		Error     string `json:"error"`
	} `json:"status"`
}

type progress struct {
	Seq    int    `json:"seq"`
	Step   string `json:"step"`
	Status string `json:"status"`
	Detail string `json:"detail"`
}

type proof struct {
	Kind      string `json:"kind"`
	Ref       string `json:"ref"`
	Title     string `json:"title"`
	Text      string `json:"text"`
	Container string `json:"container,omitempty"`
}

type diagnosis struct {
	IncidentID  string   `json:"incident_id"`
	Title       string   `json:"title"`
	Workload    string   `json:"workload"`
	Severity    string   `json:"severity"`
	RootCause   string   `json:"root_cause"`
	Explanation string   `json:"explanation"`
	FixSteps    []string `json:"fix_steps"`
	Commands    []string `json:"commands"`
	Verify      []string `json:"verify"`
	Prevention  string   `json:"prevention,omitempty"`
	Confidence  int      `json:"confidence"`
	Evidence    []string `json:"evidence"`
	Proof       []proof  `json:"proof"`
	Affected    []string `json:"affected"`
	Source      string   `json:"source"`
	Note        string   `json:"note,omitempty"`
	Model       string   `json:"model,omitempty"`
}

type gap struct {
	Collector string `json:"collector"`
	Error     string `json:"error"`
}

type report struct {
	ClusterID string         `json:"cluster_id"`
	Namespace *string        `json:"namespace"`
	Healthy   bool           `json:"healthy"`
	Diagnoses []diagnosis    `json:"diagnoses"`
	Gaps      []gap          `json:"gaps"`
	Checked   map[string]int `json:"checked"`
	Duration  float64        `json:"duration_seconds"`
}

type investigation struct {
	ID     string     `json:"id"`
	Status string     `json:"status"`
	Error  string     `json:"error"`
	Report *report    `json:"report"`
	Events []progress `json:"events"`
}

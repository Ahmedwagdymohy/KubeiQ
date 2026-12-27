"""How Kubernetes objects relate: which Service points at which pods, what an autoscaler scales,
what mounts a claim (ADR 0021). Shared by the Cluster Map and by the impact check in Cluster
Manager; no product owns it, and it depends on no product."""

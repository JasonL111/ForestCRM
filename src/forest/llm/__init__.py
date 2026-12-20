"""Local inference: model files, the sandboxed llama-server process, and a
client that talks to it over a Unix socket.  Nothing here listens on a
network port; only ``download`` ever opens a network connection."""

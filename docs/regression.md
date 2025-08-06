Regressions / missing:
	•	Buffered ICE before SRD: Not present. This version waits on the brokered control queue and then starts a dedicated ICE consumer afterward; it doesn’t buffer “early” signal/candidate messages that may arrive before setRemoteDescription().
	•	Backoff jitter: Signaler.connect_with_backoff() uses exponential delay but no jitter (previous version added small randomness to avoid sync retries).

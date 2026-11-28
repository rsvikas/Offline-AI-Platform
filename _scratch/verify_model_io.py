"""Validates model.onnx's I/O contract against what OnDeviceEmbedder.kt assumes."""
import numpy as np
import onnxruntime as ort

session = ort.InferenceSession("app/src/main/assets/models/model.onnx", providers=["CPUExecutionProvider"])

print("inputs:")
for info in session.get_inputs():
    print(f"  {info.name}: type={info.type}, shape={info.shape}")
print("outputs:")
for info in session.get_outputs():
    print(f"  {info.name}: type={info.type}, shape={info.shape}")

input_names = {i.name for i in session.get_inputs()}
feed = {}
seq = 8
shape = (1, seq)
feed["input_ids"] = np.array([[101, 7592, 2088, 999, 102, 0, 0, 0]], dtype=np.int64)[:1, :seq]
mask = [1, 1, 1, 1, 1, 0, 0, 0]
feed["attention_mask"] = np.array([mask], dtype=np.int64)
if any(n.lower() == "token_type_ids" for n in input_names):
    feed["token_type_ids"] = np.zeros(shape, dtype=np.int64)

run_feed = {k: v for k, v in feed.items() if k in input_names}
outputs = session.run(None, run_feed)
out = outputs[0]
print(f"ran with inputs {sorted(run_feed)}")
print(f"output[0] shape: {out.shape}")

if out.ndim == 3:
    tokens = out[0]
    summed = (tokens[:5] * np.array(mask[:5])[:, None]).sum(axis=0) / 5.0
    norm = summed / np.linalg.norm(summed)
    print(f"mean-pooled + normalized -> {norm.shape}, dim={norm.shape[0]}, norm={np.linalg.norm(norm):.4f}")
    print("matches OnDeviceEmbedder assumptions (meanPool+L2):", norm.shape[0] == 384)
elif out.ndim == 2:
    v = out[0] / np.linalg.norm(out[0])
    print(f"already-pooled -> dim={v.shape[0]}, matches:", v.shape[0] == 384)
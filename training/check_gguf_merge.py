"""Exercise the optional GGUF merger on small known matrices, never model weights."""

from pathlib import Path
from tempfile import TemporaryDirectory

from training.merge_gguf_adapter import digest, merge


def main():
    import gguf
    import numpy as np

    with TemporaryDirectory(prefix="ncfu-gguf-check-") as temp:
        root = Path(temp)
        original = np.arange(6, dtype=np.float32).reshape(2, 3)
        a = np.array([[1, 2, 3]], dtype=np.float16)
        b = np.array([[2], [4]], dtype=np.float16)
        for dtype in (gguf.GGMLQuantizationType.F32, gguf.GGMLQuantizationType.BF16):
            base, adapter, output = (root / f"{dtype}-{name}.gguf" for name in ("b", "a", "o"))
            writer = gguf.GGUFWriter(base, "gemma4")
            encoded = gguf.quants.quantize(original, dtype)
            writer.add_tensor("test.weight", encoded, raw_dtype=dtype)
            writer.write_header_to_file()
            writer.write_kv_data_to_file()
            writer.write_tensors_to_file()
            writer.close()
            writer = gguf.GGUFWriter(adapter, "gemma4")
            writer.add_type("adapter")
            writer.add_string("adapter.type", "lora")
            writer.add_float32("adapter.lora.alpha", 2.0)
            writer.add_tensor("test.weight.lora_a", a)
            writer.add_tensor("test.weight.lora_b", b)
            writer.write_header_to_file()
            writer.write_kv_data_to_file()
            writer.write_tensors_to_file()
            writer.close()
            before = digest(base)
            report = merge(base, adapter, output, scale=0.5)
            reader = gguf.GGUFReader(output)
            tensor = reader.tensors[0]
            actual = gguf.quants.dequantize(tensor.data, tensor.tensor_type)
            np.testing.assert_array_equal(actual, original + b.astype("f4") @ a)
            reader.data._mmap.close()
            assert digest(base) == before and report["merged_tensors"] == 1
            try:
                merge(base, adapter, output)
            except ValueError:
                pass
            else:
                raise AssertionError("Existing output must not be overwritten")
    print("F32 and BF16 results, source preservation and overwrite refusal passed")


if __name__ == "__main__":
    main()

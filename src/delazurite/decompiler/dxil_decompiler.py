import struct
import subprocess

from delazurite.tempfile import CustomTempFile

# Note: this module must not import anything from delazurite.material on the
# module level, as that would create a circular import
# (material.py -> dxil_decompiler.py -> material package).

STAGE_FLAGS = {
    "Fragment": "frag",
    "Vertex": "vert",
    "Compute": "comp",
    "Unknown": "frag",
}


def parse_dxbc_chunks(data: bytes) -> dict[str, bytes]:
    """
    Parses a DXBC shader container and returns a dictionary, mapping chunk
    fourcc names to their contents.

    Container layout: magic (4 bytes), checksum (16 bytes), version (4 bytes),
    total size (4 bytes), chunk count (4 bytes), followed by an array of chunk
    offsets. Each chunk consists of a fourcc name, its size and its content.

    For example, shaders compiled with shader model 6.x contain a "DXIL" chunk
    with DXIL bitcode, while shaders compiled with older shader models (4.x, 5.x)
    contain legacy bytecode chunks like "SHDR" or "SHEX" instead.
    """
    chunks: dict[str, bytes] = {}

    if len(data) < 32 or data[:4] != b"DXBC":
        return chunks

    chunk_count = struct.unpack_from("<I", data, 28)[0]
    if 32 + chunk_count * 4 > len(data):
        return chunks

    for i in range(chunk_count):
        offset = struct.unpack_from("<I", data, 32 + 4 * i)[0]
        if offset + 8 > len(data):
            continue

        fourcc = data[offset : offset + 4]
        size = struct.unpack_from("<I", data, offset + 4)[0]
        content = data[offset + 8 : offset + 8 + size]

        try:
            name = fourcc.decode("latin-1")
        except UnicodeDecodeError:
            continue

        chunks[name] = content

    return chunks


def has_dxil(data: bytes) -> bool:
    """
    Checks whether provided shader bytes are a DXBC container with DXIL bitcode.
    """
    return "DXIL" in parse_dxbc_chunks(data)


class DxilSpirv:
    """
    dxil-spirv translator wrapper. Converts DXIL shaders (from DXBC containers)
    into SPIR-V modules.
    """

    dxil_spirv_path: str

    def __init__(self, dxil_spirv_paths: list[str] | str | None = None) -> None:
        if dxil_spirv_paths is None:
            dxil_spirv_paths = ["./dxil-spirv", "dxil-spirv"]
        elif isinstance(dxil_spirv_paths, str):
            dxil_spirv_paths = [dxil_spirv_paths]

        self.dxil_spirv_path = ""

        for path in dxil_spirv_paths:
            try:
                result = subprocess.run([path, "--help"], capture_output=True)
            except FileNotFoundError:
                pass
            else:
                self.dxil_spirv_path = path
                break

        if not self.dxil_spirv_path:
            raise Exception(
                f"Error! No valid dxil-spirv translator was found in the list {dxil_spirv_paths}"
            )

        if result.returncode and not result.stdout and not result.stderr:
            raise Exception(f"Error! dxil-spirv executable is not working: {path}")

    def translate(self, input_path: str, output_path: str, options: list[str] | None = None):
        if options is None:
            options = []

        args = [self.dxil_spirv_path, input_path, *options, "--output", output_path]

        result = subprocess.run(args, capture_output=True)

        log = []
        if result.stdout:
            log.append(result.stdout.decode())
        if result.stderr:
            log.append(result.stderr.decode())

        has_log = bool(log)
        log = "\n\n".join([""] + log + ["Command: " + " ".join(args)])

        if result.returncode:
            raise Exception(log)

        if has_log:
            print(log)


class SpirvCross:
    """
    spirv-cross decompiler wrapper. Converts SPIR-V modules into readable
    HLSL or GLSL source code.
    """

    spirv_cross_path: str

    def __init__(self, spirv_cross_paths: list[str] | str | None = None) -> None:
        if spirv_cross_paths is None:
            spirv_cross_paths = ["./spirv-cross", "spirv-cross"]
        elif isinstance(spirv_cross_paths, str):
            spirv_cross_paths = [spirv_cross_paths]

        self.spirv_cross_path = ""

        for path in spirv_cross_paths:
            try:
                result = subprocess.run([path, "--help"], capture_output=True)
            except FileNotFoundError:
                pass
            else:
                self.spirv_cross_path = path
                break

        if not self.spirv_cross_path:
            raise Exception(
                f"Error! No valid spirv-cross decompiler was found in the list {spirv_cross_paths}"
            )

        if result.returncode and not result.stdout and not result.stderr:
            raise Exception(f"Error! spirv-cross executable is not working: {path}")

    def decompile(
        self,
        input_path: str,
        output_path: str,
        stage_name: str = "Fragment",
        hlsl: bool = False,
        options: list[str] | None = None,
    ):
        if options is None:
            options = []

        args = [self.spirv_cross_path, input_path]

        if hlsl:
            args.append("--hlsl")

            # Some instructions (like roundEven) are only supported
            # starting with shader model 6.2.
            if not any(option.startswith("--shader-model") for option in options):
                args.extend(("--shader-model", "62"))
        else:
            # GLSL 120 output uses the `attribute` / `varying` syntax and
            # gl_FragColor, which matches the style expected by the restore
            # processing pipeline.
            if not any(option.startswith("--version") for option in options):
                args.extend(("--version", "120"))

        stage_flag = STAGE_FLAGS.get(stage_name)
        if stage_flag:
            args.extend(("--stage", stage_flag))

        args.extend(options)
        args.extend(("--output", output_path))

        result = subprocess.run(args, capture_output=True)

        log = []
        if result.stdout:
            log.append(result.stdout.decode())
        if result.stderr:
            log.append(result.stderr.decode())

        has_log = bool(log)
        log = "\n\n".join([""] + log + ["Command: " + " ".join(args)])

        if result.returncode:
            raise Exception(log)

        if has_log:
            print(log)


def decompile_dxbc(
    shader_bytes: bytes,
    stage_name: str,
    dxil_spirv: DxilSpirv,
    spirv_cross: SpirvCross,
    spirv_cross_args: list[str] | None = None,
    hlsl: bool = False,
    dxil_spirv_args: list[str] | None = None,
) -> str | None:
    """
    Attempts to decompile a single compiled shader (DXBC container with DXIL
    bitcode) into HLSL (with `hlsl=True`, for the DXC backend) or GLSL (with
    `hlsl=False`, for the BGFX backend) source code, using dxil-spirv and
    spirv-cross tools. The `dxil_spirv_args` and `spirv_cross_args` arguments
    are passed to the respective tools as additional command line options.

    Returns None if provided shader bytes are not a DXBC container with DXIL
    bitcode (for example, legacy SM 4.x/5.x bytecode), otherwise returns
    decompiled source code.
    """
    if not has_dxil(shader_bytes):
        return None

    if spirv_cross_args is None:
        spirv_cross_args = []
    if dxil_spirv_args is None:
        dxil_spirv_args = []

    with CustomTempFile(suffix=".dxbc") as input_file:
        input_file.write(shader_bytes)
        input_file.close()

        with CustomTempFile() as spirv_file:
            dxil_spirv.translate(input_file.name, spirv_file.name, dxil_spirv_args)
            spirv_file.close()

            with CustomTempFile(suffix=".hlsl" if hlsl else ".glsl") as output_file:
                output_file.close()

                spirv_cross.decompile(
                    spirv_file.name, output_file.name, stage_name, hlsl, spirv_cross_args
                )

                with open(output_file.name) as f:
                    return f.read()

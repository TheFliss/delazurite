import argparse
import time
import os
import sys
import json

from concurrent.futures import ProcessPoolExecutor

from delazurite import util
import delazurite.project.project
from delazurite.material import Material
from delazurite.material.stage import ShaderStage
from delazurite.material.platform import ShaderPlatform
from delazurite.material.encryption import EncryptionType
from delazurite.compiler.macro_define import MacroDefine


def list_packed_materials(args) -> list[str]:
    material_files = []
    if len(args.inputs) == 0:
        raise Exception("Material path argument was expected")

    for material_path in args.inputs:
        if not os.path.exists(material_path):
            raise Exception("Invalid path to material or folder")

        if os.path.isfile(material_path):
            material_files.append(material_path)
        else:
            for entry in os.listdir(material_path):
                entry: str
                file_path = os.path.join(material_path, entry)
                if os.path.isfile(file_path) and file_path.endswith(Material.EXTENSION):
                    material_files.append(file_path)

    return material_files


def list_unpacked_materials(args):
    material_folders = []
    for path in args.inputs:
        if not os.path.exists(path):
            raise Exception("Invalid path to material or folder")

        if os.path.isfile(path) and os.path.basename(path) == "material.json":
            material_folders.append(os.path.dirname(path))
        elif os.path.isdir(path) and os.path.isfile(
            os.path.join(path, "material.json")
        ):
            material_folders.append(path)
        elif os.path.isdir(path):
            for child_path in os.listdir(path):
                child_path = os.path.join(path, child_path)
                if os.path.isdir(child_path) and os.path.isfile(
                    os.path.join(child_path, "material.json")
                ):
                    material_folders.append(child_path)

    return material_folders


def unpack(args):
    if args.output != "" and not os.path.exists(args.output):
        os.makedirs(args.output)

    for file in list_packed_materials(args):
        file_name: str = os.path.basename(file)
        print(file_name)

        material = Material.load_bin_file(file, args.platforms_to_skip)
        if args.sort_flags:
            material.sort_variants()

        # That should keep the project protected legally.
        skip_shaders = args.skip_shaders
        if not args.decrypt_for_personal_use:
            print(
                f"Warning! {material.name} material is encrypted. "
                "This tool cannot be used to obtain decrypted shaders."
            )
            skip_shaders = True

        material.store(
            file_name.removesuffix(Material.EXTENSION), args.output, skip_shaders, args.clear
        )


def pack(args):
    if args.output != "" and not os.path.exists(args.output):
        os.makedirs(args.output)

    for file in list_unpacked_materials(args):
        file_name: str = os.path.basename(os.path.abspath(file)) + Material.EXTENSION
        print(file_name)

        material = Material()
        material.load_unpacked_material(file)

        with open(os.path.join(args.output, file_name), "wb") as f:
            material.write(f)


def label(args):
    if args.output != "" and not os.path.exists(args.output):
        os.makedirs(args.output)

    for file in list_packed_materials(args):
        file_name: str = os.path.basename(file)
        print(file_name)

        material = Material.load_bin_file(file)
        material.label()
        with open(os.path.join(args.output, file_name), "wb") as f:
            material.write(f)


def clear(args):
    if args.output != "" and not os.path.exists(args.output):
        os.makedirs(args.output)

    for file in list_packed_materials(args):
        file_name: str = os.path.basename(file)
        print(file_name)

        material = Material.load_bin_file(file)

        for shader_pass in material.passes:
            for variant in shader_pass.variants:
                for shader in variant.shaders:
                    shader.bgfx_shader.shader_bytes = bytes()

        material.encryption = EncryptionType.NONE
        with open(os.path.join(args.output, file_name), "wb") as f:
            material.write(f)


def restore_single_material(args, file: str):
    file_name: str = os.path.basename(file)
    print(file_name)
    file_name = file_name.removesuffix(Material.EXTENSION)
    material = Material.load_bin_file(file)

    material.passes.sort(key=lambda x: x.name)
    material.sort_variants()
    varying = material.restore_varying_def(args.timeout)
    if varying:
        with open(os.path.join(args.output, file_name + ".varying.def.sc"), "w") as f:
            f.write(varying)
    else:
        print(
            "Failed to generate varying.def.sc file, no input/output definitions were found in the target material."
        )

    # That should keep the project safe legally.
    if material.encryption != EncryptionType.NONE:
        print(
            f"Warning! {file_name} material is encrypted. "
            "This tool cannot be used to restore decrypted shaders."
        )
        return

    shader_codes = material.restore_shaders(
        {ShaderPlatform.ESSL_310},
        set(ShaderStage),
        args.split_passes,
        args.merge_stages,
        not args.no_processing,
        args.timeout,
    )
    for platform, stage, shader_pass, code in shader_codes:
        file_name_tokens = [file_name]
        if args.split_passes:
            file_name_tokens.append(shader_pass)
        file_name_tokens.append(platform.name)
        if not args.merge_stages:
            file_name_tokens.append(stage.name)
        file_name_tokens.append(
            platform.file_extension() if args.no_processing else "sc"
        )
        with open(
            os.path.join(args.output, ".".join(file_name_tokens)),
            "w",
        ) as f:
            f.write(code)


def restore(args):
    if args.output != "" and not os.path.exists(args.output):
        os.makedirs(args.output)

    paths = list_packed_materials(args)

    # Roughly sort tasks by complexity (estimated from file size).
    paths = list(zip(paths, (os.path.getsize(p) for p in paths)))
    paths.sort(key=lambda f: f[1], reverse=True)
    paths = [p[0] for p in paths]

    with ProcessPoolExecutor(max_workers=args.max_workers or None) as executor:
        # Normally, workers will not raise any exceptions during execution
        # but iterating over results will raise them properly.
        for _ in executor.map(restore_single_material, [args] * len(paths), paths):
            pass


def build(args):
    if args.output != "" and not os.path.exists(args.output):
        os.makedirs(args.output)

    defines = [MacroDefine.from_string(d) for d in args.defines]
    for path in args.inputs:
        print(f'Compiling project "{path}"')
        delazurite.project.project.compile(
            path,
            args.profile,
            args.output,
            args.materials,
            args.exclude,
            defines,
            args.shaderc,
            args.dxc,
            args.shaderc_args,
            args.dxc_args,
            args.max_workers or None,
            not args.skip_validation,
            args.glslang,
        )


def _format_info(obj: list | dict, depth=0) -> str:
    INDENT = "  "
    SEPARATOR = INDENT + "- "
    txt = "\n" if depth and obj else ""
    if isinstance(obj, list):
        txt += "\n".join(
            (SEPARATOR if depth else "") + _format_info(val, depth + 1) for val in obj
        )
        if obj and depth > 1:
            txt = INDENT + txt.replace("\n", "\n" + INDENT)
    elif isinstance(obj, dict):
        txt += "\n".join(
            (SEPARATOR if depth else "")
            + str(key)
            + (f" ({len(val)})" if isinstance(val, list) else "")
            + ": "
            + _format_info(val, depth + 1)
            for key, val in obj.items()
        )
        if obj and depth > 1:
            txt = INDENT + txt.replace("\n", "\n" + INDENT)
    else:
        return str(obj)

    return txt


def info(args):
    for file in list_packed_materials(args):
        file_name: str = os.path.basename(file)
        material = Material.load_bin_file(file)

        shader_count = 0
        for shader_pass in material.passes:
            for variant in shader_pass.variants:
                shader_count += len(variant.shaders)

        material.buffers.sort(key=lambda x: x.register_slot)
        material.sort_variants()
        material.passes.sort(key=lambda x: x.name)
        material.uniforms.sort(key=lambda x: x.name)

        platforms = [p.name for p in material.get_platforms()]
        platforms.sort()
        stages = [p.name for p in material.get_stages()]
        stages.sort()

        passes_object = {}
        output_bindings_object = {}
        for shader_pass in material.passes:
            macro = util.generate_pass_name_macro(shader_pass.name)

            reconstruction = util.reconstruct_fragment_outputs(
                shader_pass.output_binding_signature
            )

            if reconstruction is None:
                fragment_outputs = "Unknown"
            else:
                reconstruction.sort()
                fragment_outputs = ", ".join(reconstruction)
                fragment_outputs = f"[{fragment_outputs}]"
            fragment_outputs = f"{fragment_outputs} (Signature = {shader_pass.output_binding_signature})"
            passes_object[shader_pass.name] = macro
            output_bindings_object[shader_pass.name] = fragment_outputs

        info = {
            "Name": material.name,
            "Format Version": material.version,
            "Encryption": material.encryption.name,
            "Parent": material.parent,
            "Total Shaders": shader_count,
            "Platforms": platforms,
            "Stages": stages,
            "Passes": passes_object,
            "Fragment Output Bindings": output_bindings_object,
            "Flags": {
                key: {v: util.generate_flag_name_macro(key, v) for v in value}
                for key, value in material.get_flag_definitions().items()
            },
            "Buffers": {
                f"{b.precision.name} {b.type.name} {b.name}{' '+ b.texture_format if b.texture_format else ''}": {
                    "Register Slot": b.register_slot,
                    "Binding Slot": b.binding_slot,
                    "Slot Count": b.slot_count,
                    "Unordered Access": b.unordered_access,
                    "Texture Path": b.texture_path,
                    "Sampler State": (
                        {
                            "Texture Filter": b.sampler_state.filter.name,
                            "Texture Wrap": b.sampler_state.wrapping.name,
                        }
                        if b.sampler_state
                        else ""
                    ),
                    "Custom Type Info": (
                        {
                            "Struct": b.custom_type_info.struct,
                            "Size": b.custom_type_info.size,
                        }
                        if b.custom_type_info
                        else ""
                    ),
                }
                for b in material.buffers
            },
            "Uniforms": [
                f"{u.type.name} {u.name}{'['+str(u.count)+']' if u.count > 1 else ''}{(' = [' + ', '.join(str(d) for d in u.default)+']') if u.default else ''}"
                for u in material.uniforms
            ],
            "Uniform Overrides": sorted(
                [
                    f"{key}: {value}"
                    for key, value in material.uniform_overrides.items()
                ],
            ),
        }
        print(f"#### {file_name} ####")
        print(_format_info(info))


def serialize(args):
    for file in list_packed_materials(args):
        file_name: str = os.path.basename(file).removesuffix(Material.EXTENSION)
        print(file_name)

        material = Material.load_bin_file(file)

        material.buffers.sort(key=lambda x: x.name)
        material.uniforms.sort(key=lambda x: x.name)
        material.passes.sort(key=lambda x: x.name)
        material.sort_variants()

        material.store_minimal(file_name, args.output)


def convert(args):
    for file in list_packed_materials(args):
        file_name: str = os.path.basename(file)
        print(file_name)

        material = Material.load_bin_file(file)
        material.version = args.version

        with open(os.path.join(args.output, file_name), "wb") as f:
            material.write(f)

def create_project(args):
    if args.project_path != "" and not os.path.exists(args.project_path):
        os.makedirs(args.project_path)

    project_config_path = os.path.join(args.project_path, "project.json")

    config_temp = {
        "base_profile": {
            "platforms": args.platforms,
            "merge_source": args.merge_source,
            "include_patterns": []
        }
    }

    with open(project_config_path, "w", encoding="utf-8") as json_file:
        json.dump(config_temp, json_file, indent=2)

def create_material(args):
    if args.project_path != "" and not os.path.exists(args.project_path):
        raise Exception("The path to the project does not exist")

class HelpOnErrorParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_help()
        print(f"\nError: {message}\n", file=sys.stderr)
        sys.exit(2)

def main():
    parser = HelpOnErrorParser(
        description="Unofficial shader development tool and reverse engineering for Minecraft: Bedrock Edition with RenderDragon graphics engine",
        epilog="For more information, see documentation at https://veka0.github.io/lazurite/",
    )

    commands = {
        "unpack": unpack,
        "pack": pack,
        "label": label,
        "restore": restore,
        "build": build,
        "info": info,
        "clear": clear,
        "serialize": serialize,
        "convert": convert,
        "create": create_project,
        "create-material": create_material,
    }

    # Common arguments.
    parent_parser = argparse.ArgumentParser(add_help=False)
    parent_parser.add_argument("inputs", nargs="+", help="List of inputs")
    parent_parser.add_argument("-o", "--output", type=str, default="", help="Output path")

    subparsers = parser.add_subparsers(dest="command", required=True, help="Command to use")

    # Unpack arguments.
    group = subparsers.add_parser("unpack", parents=[parent_parser], help="unpack .materian.bin files")
    group.add_argument(
        "--sort-flags",
        action="store_true",
        help="Sorts variants and flags alphabeticaly during unpacking",
    )
    group.add_argument(
        "--skip-shaders",
        action="store_true",
        help="Don't unpack compiled shaders"
    )
    group.add_argument(
        "--platforms-to-skip",
        type=str,
        nargs="*",
        default=[],
        help="Don't unpack platform-specific compiled shaders"
    )
    group.add_argument(
        "--clear",
        action="store_true",
        help="Delete an existing output directory"
    )
    group.add_argument(
        "--decrypt-for-personal-use",
        action="store_true",
        help="Don't use if materials are encrypted"
    )
    group.add_argument(
        "-d",
        "--decompile-dxil",
        type=str,
        help="...",
    )
    group.add_argument("--dxil-spirv", type=str, default=None, help="dxil-spirv decompiler command")

    # Pack arguments.
    group = subparsers.add_parser("pack", parents=[parent_parser], help="Pack the unpacked .material.bin")

    # Label arguments.
    group = subparsers.add_parser("label", parents=[parent_parser], help="...")

    # Restore arguments.
    group = subparsers.add_parser("restore", parents=[parent_parser], help="Try to restore the shader code from .material.bin")
    group.add_argument(
        "--max-workers",
        type=int,
        default=0,
        help="Maximum numbers of cores or processes to use during restore or build commands",
    )
    group.add_argument(
        "--no-processing",
        action="store_true",
        help="Disable additional processing used for converting from restored GLSL to BGFX SC",
    )
    group.add_argument(
        "--timeout",
        type=float,
        default=10,
        help="Maximum time allowed for slow search restoring algorithm, in seconds",
    )
    group.add_argument(
        "--split-passes",
        action="store_true",
        help="Restore separate files for individual passes",
    )
    group.add_argument(
        "--merge-stages",
        action="store_true",
        help="Restore shader stages in a single file",
    )
    # Not implemented.
    # cli_parser.add_argument("--stages", default=["all"], nargs="*")
    # cli_parser.add_argument("--platforms", default=["essl_310"], nargs="*")

    # Build arguments.
    group = subparsers.add_parser("build", parents=[parent_parser], help="Build the project")
    group.add_argument(
        "-p",
        "--profile",
        type=str,
        nargs="*",
        help="Profiles to use when building projects",
    )
    group.add_argument(
        "-m",
        "--materials",
        type=str,
        nargs="*",
        default=[],
        help="Glob patterns for choosing materials during project compilation.",
    )
    group.add_argument(
        "-e",
        "--exclude",
        type=str,
        nargs="*",
        default=[],
        help="Glob patterns for excluding materials during project compilation.",
    )
    group.add_argument(
        "-d",
        "--defines",
        type=str,
        nargs="*",
        default=[],
        help="Additional defines, passed to shader compiler",
    )
    group.add_argument(
        "--max-workers",
        type=int,
        default=0,
        help="Maximum numbers of cores or processes to use during restore or build commands",
    )
    group.add_argument(
        "--shaderc", type=str, default=None, help="SHADERC compiler command"
    )
    group.add_argument("--dxc", type=str, default=None, help="DXC compiler command")
    group.add_argument(
        "--shaderc-args",
        type=str,
        nargs="*",
        default=[],
        help="Additional SHADERC compiler arguments",
    )
    group.add_argument(
        "--dxc-args",
        type=str,
        nargs="*",
        default=[],
        help="Additional DXC compiler arguments",
    )
    group.add_argument(
        "--skip-validation",
        action="store_true",
        help="Do not validate compiled GLSL and ESSL code.",
    )
    group.add_argument(
        "--glslang", type=str, default=None, help="glslang validator command"
    )

    # Info arguments.
    group = subparsers.add_parser("info", parents=[parent_parser], help="...")

    # Clear arguments.
    group = subparsers.add_parser("clear", parents=[parent_parser], help="...")

    # Serialize arguments.
    group = subparsers.add_parser("serialize", parents=[parent_parser], help="...")

    # Convert arguments
    group = subparsers.add_parser("convert", parents=[parent_parser], help="...")
    group.add_argument(
        "-v",
        "--version",
        type=int,
        default=Material.LATEST_VERSION,
        help="Output material format version",
    )

    # Create project arguments
    group = subparsers.add_parser("create-project", parents=[parent_parser], help="...")
    group.add_argument(
        "-P",
        "--project-path",
        type=str,
        required=True,
        help="...",
    )
    group.add_argument(
        "--platforms",
        type=str,
        nargs="*",
        default=[],
        help="...",
    )
    group.add_argument(
        "--merge-source",
        type=str,
        nargs="*",
        default=[],
        help="...",
    )
    #group.add_argument(
    #    "-p",
    #    "--project-path",
    #    type=int,
    #    required=True,
    #    help="Output material format version",
    #)

    # Create project materials arguments
    group = subparsers.add_parser("create-material", parents=[parent_parser], help="...")
    group.add_argument(
        "-P",
        "--project-path",
        type=str,
        required=True,
        help="...",
    )

    # Execute command.
    args = parser.parse_args()
    current_time = time.perf_counter()

    commands[args.command](args)

    print(f"Completed in {round(time.perf_counter() - current_time, 2)} seconds")

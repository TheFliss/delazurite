import copy

from delazurite.material.stage import ShaderStage


class ShaderFileOverwrite:
    entry_point: str
    fragment: str
    vertex: str
    compute: str
    unknown: str
    varying: str
    # Per-variant and per-platform source file overwrites. Variant keys are
    # either variant indices ("0", "1", ...) or variant flags joined as
    # "FLAG=value,..." strings. Platform keys are platform names
    # ("Direct3D_SM65", ...). Values inherit unset fields from the parent.
    variants: dict[str, "ShaderFileOverwrite"]
    platforms: dict[str, "ShaderFileOverwrite"]

    def __init__(self) -> None:
        self.entry_point = ""
        self.fragment = "shaders/fragment.sc"
        self.vertex = "shaders/vertex.sc"
        self.compute = "shaders/compute.sc"
        self.unknown = "shaders/unknown.sc"
        self.varying = "shaders/varying.def.sc"
        self.variants = {}
        self.platforms = {}

    def read_json(self, json_data: dict):
        self.entry_point = json_data.get("entry_point", self.entry_point)
        self.fragment = json_data.get("fragment", self.fragment)
        self.vertex = json_data.get("vertex", self.vertex)
        self.compute = json_data.get("compute", self.compute)
        self.unknown = json_data.get("unknown", self.unknown)
        self.varying = json_data.get("varying", self.varying)

        self.variants = {}
        for key, value in (json_data.get("variants") or {}).items():
            overwrite = copy.copy(self)
            overwrite.variants = {}
            overwrite.platforms = {}
            overwrite.read_json(value)
            self.variants[str(key)] = overwrite

        self.platforms = {}
        for key, value in (json_data.get("platforms") or {}).items():
            overwrite = copy.copy(self)
            overwrite.variants = {}
            overwrite.platforms = {}
            overwrite.read_json(value)
            self.platforms[str(key)] = overwrite

    def get_variant_overwrite(
        self, variant_index: int, flags: dict[str, str] | None = None
    ) -> "ShaderFileOverwrite | None":
        """
        Returns a variant-specific file overwrite, if configured. Variants can
        be referenced by their zero-based index or by their flags joined as
        "FLAG=value,..." strings.
        """
        overwrite = self.variants.get(str(variant_index), None)

        if overwrite is None and flags:
            flags_key = ",".join(f"{k}={v}" for k, v in sorted(flags.items()))
            overwrite = self.variants.get(flags_key, None)

        return overwrite

    def get_stage(self, stage: ShaderStage, platform_name: str | None = None):
        if platform_name is not None:
            platform_overwrite = self.platforms.get(platform_name, None)
            if platform_overwrite is not None:
                return platform_overwrite.get_stage(stage)

        if stage == ShaderStage.Fragment:
            return self.fragment
        if stage == ShaderStage.Vertex:
            return self.vertex
        if stage == ShaderStage.Compute:
            return self.compute
        if stage == ShaderStage.Unknown:
            return self.unknown

#!/usr/bin/env python3
"""usage: unversioned.py <usmap> <package base or dir>... [--export NAME] [--stats]

Reads the values of an unversioned UE 5.6 package (PKG_UnversionedProperties: RogueCore's own), which carry no tags:
a header of u16 fragments and a zero mask, then the values in the struct's schema order (UnversionedPropertySerialization
.cpp). The schema is FUnversionedStructSchema::Create's: the struct's PropertyLink, each property ArrayDim times. And
PropertyLink is UStruct::Link's TFieldIterator walk (Class.cpp 1062-1101, UnrealType.h 6736-6790): the struct's OWN
ChildProperties first, then its super's, up to the root - derived first, not super first. CUE4Parse indexes the same
way (an index past a struct's own count goes to its super, less that count).

Where each struct's own ChildProperties come from:
- a Blueprint class or UserDefinedStruct: its package, which serializes ChildProperties in order (UStruct::Serialize);
- a native class or struct: the Dumper-7 usmap of the same build (<dump>/Mappings/<version>.usmap). Its per-struct
  index is the members sorted by offset, a bitfield's bools by bit (Dumper-7 PredefinedMembers.h
  CompareUnrealProperties), which equals ChildProperties order because UHT emits a class's properties in declaration
  order (ConstructFProperties walks the array backwards and prepends, UObjectGlobals.cpp 6572) and MSVC lays members
  out in declaration order. Checked, not assumed: a decode must read every value to the export's end (Decoder.object's
  `exact`), which a wrong order breaks at the first two neighbours of different sizes. A usmap of ANOTHER build is
  only sometimes caught that way: see build_check.

How a value reads (5.6 source): a numeric, enum or native bool at the top of an unversioned struct is its raw integer
(FUnversionedPropertySerializer::SerializeAsInteger); everything else, and every container element, goes through the
property's SerializeItem - there an enum is an FName (FEnumProperty / FByteProperty::SerializeItem), a soft path an
index into the package's SoftObjectPathList (FLinkerLoad::operator<<(FSoftObjectPath&)), a struct with a native
serializer its own bytes (NATIVE below), an immutable one its properties back to back (SerializeBin), any other one
an unversioned struct again.

As a module: Usmap(path), Decoder(usmap).object(pkg, export index) -> Values (a list of Value), or raises Undecodable."""
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import uasset_io
from uasset_io import R


# ---- the usmap (Dumper-7's MappingGenerator.cpp; CUE4Parse's TypeMappings reader)

# EMappingsTypeFlags, Dumper-7 Enums.h 324: the order is the file format.
USMAP_TYPES = ['ByteProperty', 'BoolProperty', 'IntProperty', 'FloatProperty', 'ObjectProperty', 'NameProperty',
               'DelegateProperty', 'DoubleProperty', 'ArrayProperty', 'StructProperty', 'StrProperty', 'TextProperty',
               'InterfaceProperty', 'MulticastDelegateProperty', 'WeakObjectProperty', 'LazyObjectProperty',
               'AssetObjectProperty', 'SoftObjectProperty', 'UInt64Property', 'UInt32Property', 'UInt16Property',
               'Int64Property', 'Int16Property', 'Int8Property', 'MapProperty', 'SetProperty', 'EnumProperty',
               'FieldPathProperty', 'OptionalProperty', 'Utf8StrProperty', 'AnsiStrProperty', 'ClassProperty',
               'MulticastInlineDelegateProperty', 'SoftClassProperty']


class Prop:
    """One property of a schema: its name, ArrayDim and type. A type is a tuple: (kind,), ('StructProperty', ref),
    ('EnumProperty', underlying type, enum name), (Array/Set/OptionalProperty, inner), ('MapProperty', key, value).
    A struct ref is a native struct's name (the usmap's key) or (Package, export index) of a UserDefinedStruct."""
    __slots__ = ('name', 'dim', 'type')

    def __init__(s, name, dim, type): s.name, s.dim, s.type = name, dim, type
    def __repr__(s): return '%s %s%s' % (type_name(s.type), s.name, '[%d]' % s.dim if s.dim != 1 else '')


def type_name(t):
    k = t[0]
    if k == 'StructProperty':
        ref = t[1]
        return 'struct %s' % (ref if isinstance(ref, str) else ref[1] if ref[0] == 'missing' else ref[0].path(ref[1] + 1))
    if k == 'EnumProperty': return 'enum %s' % t[2]
    if k == 'MapProperty': return 'TMap<%s, %s>' % (type_name(t[1]), type_name(t[2]))
    if k in ('ArrayProperty', 'SetProperty', 'OptionalProperty'): return '%s<%s>' % (k[:-8], type_name(t[1]))
    return k


class Usmap:
    """A .usmap: {struct name: (super name or None, [Prop] in the struct's own schema order)}, {enum name: {value:
    name}}. Versions 0-4 (Initial .. ExplicitEnumValues), uncompressed or zstd (method 3, which needs Python 3.14's
    compression.zstd: every RC usmap Dumper-7 wrote is one). A versioned usmap, another method or a Python without
    zstd raises ValueError / ImportError."""

    def __init__(s, path):
        s.path = path
        with open(path, 'rb') as f: b = f.read()
        r = R(b)
        if r.u16() != 0x30C4: raise ValueError('%s: not a usmap' % path)
        s.version = r.u8()
        if s.version >= 1 and r.i32():                  # PackageVersioning: FileVersionUE4/UE5, custom versions, NetCL
            raise ValueError('%s: a versioned usmap, not read here' % path)
        method, packed, size = r.u8(), r.u32(), r.u32()
        data = b[r.o:r.o + packed]
        if method == 3:
            from compression import zstd                # Python 3.14's stdlib
            data = zstd.decompress(data)
        elif method:
            raise ValueError('%s: compression method %d' % (path, method))
        if len(data) != size: raise ValueError('%s: %d bytes, the header says %d' % (path, len(data), size))
        r = R(data)
        names = []
        for _ in range(r.u32()):
            n = r.u16() if s.version >= 2 else r.u8()   # LongFName
            names.append(data[r.o:r.o + n].decode('utf-8', 'replace')); r.o += n
        s.enums = {}
        for _ in range(r.u32()):
            name = names[r.i32()]
            vals = {}
            for k in range(r.u16() if s.version >= 3 else r.u8()):     # LargeEnums
                v = r.i64() if s.version >= 4 else k                   # ExplicitEnumValues
                vals[v] = names[r.i32()]
            s.enums[name] = vals
        s.structs = {}
        for _ in range(r.u32()):
            name = names[r.i32()]
            sup = r.i32()
            r.u16()                                     # PropertyCount, ArrayDims summed
            props = []
            for _ in range(r.u16()):
                index, dim, pname = r.u16(), r.u8(), names[r.i32()]
                props.append((index, Prop(pname, dim, s._type(r, names))))
            props.sort(key=lambda ip: ip[0])
            s.structs[name] = (names[sup] if sup >= 0 else None, [p for _, p in props])

    def _type(s, r, names):
        k = USMAP_TYPES[r.u8()]
        if k == 'EnumProperty': return (k, s._type(r, names), names[r.i32()])
        if k == 'StructProperty': return (k, names[r.i32()])
        if k in ('ArrayProperty', 'SetProperty', 'OptionalProperty'): return (k, s._type(r, names))
        if k == 'MapProperty': return (k, s._type(r, names), s._type(r, names))
        return (k,)

    def schema(s, name):
        """The native struct's full schema, own properties first, then each super's (see the module doc)."""
        out = []
        while name is not None:
            sup, props = s.structs[name]
            out += props
            name = sup
        return out


def find_usmap(sdk_dir):
    """The usmap of the Dumper-7 dump an SDK dir (<dump>/SDK/SDK, genueapi's argument) sits in, else None."""
    d = os.path.join(sdk_dir, '..', '..', 'Mappings')
    found = sorted(f for f in os.listdir(d) if f.endswith('.usmap')) if os.path.isdir(d) else []
    return os.path.normpath(os.path.join(d, found[0])) if found else None


# ---- which build: the usmap's and the extract's
#
# A usmap of another build than the packages is not reliably caught by the read. Most of the time a changed class
# shifts the indices so that the header counts past the schema or the values stop short of the export's end, but where
# the properties that moved have the same sizes the bytes read cleanly under the wrong names: of RC's 4 062 CDOs that
# read against 163674's usmap, 3 724 also read against 158178's, and 39 of those under other names (BP_Elevator_Exit_Safe's
# RootComponent as ParentComponent). The value checks in read() (a bool 0 or 1, a native enum's value, an object index
# inside the package) take a few of those; only knowing the two builds takes the rest. Dumper-7 names a dump and its
# usmap <engine>-<CL>+<branch>-<project>; `pak.py extract` stamps the extract with the shipping exe's ProductVersion,
# <branch>-CL-<CL> (BUILD_STAMP, in the out dir).

BUILD_STAMP = 'pak-build.txt'


def usmap_build(path):
    """The changelist a Dumper-7 usmap is of, off its name (5.6.1-163674+Live-RogueCore.usmap), else None."""
    m = re.match(r'\d+\.\d+\.\d+-(\d+)\+', os.path.basename(path))
    return int(m.group(1)) if m else None


def extract_build(content):
    """(the stamp's text, its changelist or None) of the extract a content dir (<out>/RogueCore/Content) is in: the
    BUILD_STAMP `pak.py extract` wrote in <out>, looked for up to three folders up. None when there is no stamp."""
    d = os.path.abspath(content)
    for _ in range(4):
        f = os.path.join(d, BUILD_STAMP)
        if os.path.exists(f):
            with open(f, encoding='utf-8') as fh: text = fh.readline().strip()
            m = re.search(r'CL-(\d+)', text)
            return text, int(m.group(1)) if m else None
        d = os.path.dirname(d)
    return None


def build_check(content, usmap):
    """Whether the extract at content and the usmap are of one build: (True, why), (False, why) where they are known to
    differ, (None, why) where either build is unknown."""
    u, x = usmap_build(usmap), extract_build(content)
    if x is None:
        return None, 'the extract has no %s (pak.py extract writes one)' % BUILD_STAMP
    if u is None or x[1] is None:
        return None, 'the build of %s' % ('the usmap %s' % os.path.basename(usmap) if u is None else 'the extract (%s)' % x[0])
    if u != x[1]:
        return False, 'the extract is CL-%d (%s), the usmap CL-%d' % (x[1], x[0], u)
    return True, 'CL-%d' % u


# ---- values

class Undecodable(Exception):
    """A value this reader cannot read (a native serializer it does not know, a schema it cannot find), or a read that
    went wrong: the values past it are unknown, since nothing in the data says where the next one starts."""


class Value:
    """One serialized value: the property's name, its ArrayDim index, its type, the decoded value (an int, float,
    str, (package index), list, dict, Values of a struct ...), the raw bytes it took, and zero=True for a value the
    zero mask says is zero (it takes no bytes)."""
    __slots__ = ('name', 'index', 'type', 'value', 'raw', 'zero')

    def __init__(s, name, index, type, value, raw, zero=False):
        s.name, s.index, s.type, s.value, s.raw, s.zero = name, index, type, value, raw, zero

    def __repr__(s): return '%s%s = %r' % (s.name, '[%d]' % s.index if s.index else '', s.value)


class Values(list):
    """A struct's values, in schema order; .end is where they stopped in the export's bytes."""
    def get(s, name):
        return next((v for v in s if v.name.lower() == name.lower()), None)


# What a read of bytes that are not what the schema says raises, in this reader or the package reads it calls
# (Package.struct's own search takes the same): turned into Undecodable, never let out.
BAD_READ = (IndexError, KeyError, ValueError, OverflowError, MemoryError, struct.error)

RF_CLASS_DEFAULT_OBJECT = 0x10

SCALARS = {'Int8Property': '<b', 'ByteProperty': '<B', 'BoolProperty': '<B', 'Int16Property': '<h',
           'UInt16Property': '<H', 'IntProperty': '<i', 'UInt32Property': '<I', 'Int64Property': '<q',
           'UInt64Property': '<Q', 'FloatProperty': '<f', 'DoubleProperty': '<d'}

# UStruct flags STRUCT_Immutable (NoExportTypes.h, `USTRUCT(immutable ...)`): read with SerializeBin, every property
# of the schema back to back through its SerializeItem, no header (UScriptStruct::UseBinarySerialization, Class.cpp
# 3296). Those with a native serializer write the same members in the same sizes.
IMMUTABLE = set((
    'Guid Vector3f Vector3d Vector Vector4f Vector4d Vector4 Vector2f Vector2d Vector2D TwoVectors Plane4f Plane4d Plane '
    'Ray3f Ray3d Ray Rotator3f Rotator3d Rotator Sphere3f Sphere3d Sphere Quat4f Quat4d Quat PackedNormal '
    'PackedRGB10A2N PackedRGBA16N IntPoint Int32Point Int64Point UintPoint Uint32Point Uint64Point IntRect Int32Rect '
    'Int64Rect UintRect Uint32Rect Uint64Rect Int32Vector2 Int64Vector2 IntVector2 Uint32Vector2 Uint64Vector2 '
    'UintVector2 Int32Vector Int64Vector IntVector Uint32Vector Uint64Vector UintVector Int32Vector4 Int64Vector4 '
    'IntVector4 Uint32Vector4 Uint64Vector4 UintVector4 Color LinearColor Box3f Box3d Box Box2f Box2d Box2D OrientedBox '
    'Matrix44f Matrix44d Matrix Transform3f Transform3d DateTime Timespan').split())


class Decoder:
    """Reads unversioned values against schemas: a native struct's off the usmap, a Blueprint class's or
    UserDefinedStruct's off its package (and its super's, through Package.resolve for a /Game import)."""

    def __init__(s, usmap):
        s.usmap = usmap
        s._schemas = {}

    # -- schemas

    def class_schema(s, pkg, idx):
        """The full schema of the class an FPackageIndex of pkg names: [Prop], own properties first."""
        if idx < 0:
            o = pkg.obj(idx)
            top = idx
            while pkg.obj(top)['outer']: top = pkg.obj(top)['outer']
            if pkg.obj(top)['name'].startswith('/Script/'):
                return s.native_schema(o['name'])
            found = pkg.resolve(idx)
            if not found: raise Undecodable('class %s: its package is not found' % pkg.path(idx))
            pkg, k = found
            idx = k + 1
        key = (pkg.base, idx)               # not id(pkg): a freed package's id comes back for the next one
        if key not in s._schemas:
            st = pkg.struct(idx - 1)
            if st is None: raise Undecodable('%s is no struct' % pkg.path(idx))
            own = [Prop(p.name, p.dim, s.prop_type(pkg, p)) for p in st.props]
            sup = pkg.exports[idx - 1]['super'] or st.super     # the export row's, then the body's (a struct's)
            s._schemas[key] = own + (s.class_schema(pkg, sup) if sup else [])
        return s._schemas[key]

    def native_schema(s, name):
        if name not in s.usmap.structs: raise Undecodable('struct %s: not in the usmap' % name)
        if name not in s._schemas: s._schemas[name] = s.usmap.schema(name)
        return s._schemas[name]

    def prop_type(s, pkg, p):
        """A package's FProperty (invariants.Prop) as a schema type."""
        k = p.type
        if k == 'StructProperty':
            if p.ref < 0:
                top = p.ref
                while pkg.obj(top)['outer']: top = pkg.obj(top)['outer']
                if pkg.obj(top)['name'].startswith('/Script/'): return (k, pkg.obj(p.ref)['name'])
                found = pkg.resolve(p.ref)
                return (k, found if found else ('missing', pkg.path(p.ref)))
            return (k, (pkg, p.ref - 1))
        if k == 'EnumProperty': return (k, s.prop_type(pkg, p.subs[0]), pkg.obj(p.enum)['name'] if p.enum else None)
        if k == 'ByteProperty' and p.ref: return ('EnumProperty', ('ByteProperty',), pkg.obj(p.ref)['name'])
        if k in ('ArrayProperty', 'SetProperty', 'OptionalProperty'): return (k, s.prop_type(pkg, p.subs[0]))
        if k == 'MapProperty': return (k, s.prop_type(pkg, p.subs[0]), s.prop_type(pkg, p.subs[1]))
        if k in ('MulticastInlineDelegateProperty', 'MulticastSparseDelegateProperty'): return ('MulticastDelegateProperty',)
        return (k,)

    def struct_schema(s, ref):
        """The schema of a StructProperty's struct: a native one off the usmap, a UserDefinedStruct off its package."""
        if isinstance(ref, str): return s.native_schema(ref)
        if ref[0] == 'missing': raise Undecodable('struct %s: its package is not found' % ref[1])
        return s.class_schema(ref[0], ref[1] + 1)

    # -- reading

    def object(s, pkg, i):
        """Export i's own properties, against its class's schema: Values, .end where they stopped. A schema that
        cannot be built (a parent package whose class body does not read) raises Undecodable too."""
        try: schema = s.class_schema(pkg, pkg.exports[i]['cls'])
        except BAD_READ as e: raise Undecodable('the class schema: %s' % e)
        return s.read_struct(pkg, R(pkg.blob(i)), schema)

    def checked(s, pkg, i):
        """object(), where what follows the values is what the loader reads after them, so a read that stops anywhere
        else raises Undecodable. A Blueprint class's default object is read by SerializeDefaultObject, the values alone
        (Class.cpp 6185; LinkerLoad.cpp 4789), then its SparseClassDataStruct index and, when that is not null, the
        sparse class data, an unversioned struct to the export's end (BlueprintGeneratedClass.cpp 836-878): read here,
        as .sparse. Any other object goes through UObject::Serialize: the values, then the HasGuid int32 (0, or 1 and
        a guid; Obj.cpp 1766), then the class's own native tail if it has one (a mesh component's)."""
        v, b = s.object(pkg, i), pkg.blob(i)
        flag = struct.unpack_from('<i', b, v.end)[0] if v.end + 4 <= len(b) else None
        if pkg.exports[i]['flags'] & RF_CLASS_DEFAULT_OBJECT:
            v.sparse = None
            if flag and -len(pkg.imports) <= flag <= len(pkg.exports):
                try: schema = s.class_schema(pkg, flag)
                except BAD_READ as e: raise Undecodable('the sparse class data: %s' % e)
                v.sparse = s.read_struct(pkg, R(b, v.end + 4), schema)
                if v.sparse.end == len(b): return v
            elif flag == 0 and v.end + 4 == len(b):
                return v
            raise Undecodable('the values end at %d of %d, where no sparse class data index is' % (v.end, len(b)))
        if flag not in (0, 1) or flag and v.end + 20 > len(b):
            raise Undecodable('the values end at %d of %d, where no object guid flag is' % (v.end, len(b)))
        return v

    def struct_defaults(s, pkg, i, at):
        """A UserDefinedStruct's default instance, at offset `at` of export i (UUserDefinedStruct::Serialize), the
        export's last bytes: a read that does not end there raises Undecodable."""
        try: schema = s.class_schema(pkg, i + 1)
        except BAD_READ as e: raise Undecodable('the struct schema: %s' % e)
        v = s.read_struct(pkg, R(pkg.blob(i), at), schema)
        if v.end != len(pkg.blob(i)):
            raise Undecodable('the default instance ends at %d of %d' % (v.end, len(pkg.blob(i))))
        return v

    def read_struct(s, pkg, r, schema):
        """FUnversionedHeader and the values it says (SerializeUnversionedProperties, UnversionedPropertySerialization
        .cpp 962): fragments of (skip, has zeroes, value count, last), a zero mask over the values of the fragments
        with zeroes, then the non-zero values in schema order."""
        frags, masked = [], 0
        while True:
            if r.o + 2 > len(r.b): raise Undecodable('a header past the end of the data')
            f = r.u16()
            frags.append((f & 0x7f, bool(f & 0x80), f >> 9))
            if f & 0x80: masked += f >> 9
            if f & 0x100: break
        mask = 0
        if masked:
            n = 1 if masked <= 8 else 2 if masked <= 16 else 4 * ((masked + 31) // 32)
            if r.o + n > len(r.b): raise Undecodable('a zero mask past the end of the data')
            mask = int.from_bytes(r.b[r.o:r.o + n], 'little'); r.o += n
        slots = [(p, k) for p in schema for k in range(p.dim)]
        out, at, bit = Values(), 0, 0
        for skip, zeroes, count in frags:
            at += skip
            for _ in range(count):
                if at >= len(slots): raise Undecodable('the header counts %d values past the schema\'s %d' % (at + 1, len(slots)))
                p, k = slots[at]
                zero = zeroes and bool(mask >> bit & 1)
                bit += zeroes
                if zero:
                    out.append(Value(p.name, k, p.type, 0, b'', True))
                else:
                    o = r.o
                    try: v = s.read(pkg, r, p.type, True)
                    except BAD_READ as e:
                        raise Undecodable('%s: %s' % (p.name, e))
                    except Undecodable as e:
                        raise Undecodable('%s: %s' % (p.name, e))
                    out.append(Value(p.name, k, p.type, v, r.b[o:r.o]))
                at += 1
        out.end = r.o
        return out

    def name(s, pkg, r):
        i, num = r.i32(), r.i32()
        if not 0 <= i < len(pkg.names): raise Undecodable('name index %d' % i)
        return pkg.names[i] + ('_%d' % (num - 1) if num else '')

    def read(s, pkg, r, t, top=False):
        """One value of type t at r. top: at the top of an unversioned struct, where a numeric or enum is its raw
        integer; elsewhere (a container's element, a binary struct's member) through SerializeItem."""
        k = t[0]
        if k in SCALARS:
            f = SCALARS[k]
            v = struct.unpack_from(f, r.b, r.o)[0]; r.o += struct.calcsize(f)
            if k == 'BoolProperty' and v > 1:            # a native bool's byte, a bitfield's SerializeItem: 0 or 1
                raise Undecodable('a bool of %d' % v)
            return v
        if k == 'EnumProperty':
            if not top: return s.name(pkg, r)              # FEnumProperty / FByteProperty::SerializeItem: by name
            v = s.read(pkg, r, t[1], True)
            known = s.usmap.enums.get(t[2]) if s.usmap.version >= 4 else None    # a native enum's values (ExplicitEnumValues)
            if known is not None and v not in known: raise Undecodable('%d is no value of %s' % (v, t[2]))
            return v
        if k in ('ObjectProperty', 'ClassProperty', 'WeakObjectProperty', 'InterfaceProperty'):
            v = r.i32()
            if not -len(pkg.imports) <= v <= len(pkg.exports): raise Undecodable('an object index of %d' % v)
            return ('object', v)
        if k == 'LazyObjectProperty':
            return r.guid()
        if k in ('SoftObjectProperty', 'SoftClassProperty', 'AssetObjectProperty'):
            return s.soft_path(pkg, r)
        if k == 'NameProperty':
            return s.name(pkg, r)
        if k in ('StrProperty', 'Utf8StrProperty', 'AnsiStrProperty'):
            return r.fstr()
        if k == 'TextProperty':
            return s.text(pkg, r)
        if k == 'DelegateProperty':
            return (r.i32(), s.name(pkg, r))
        if k == 'MulticastDelegateProperty':
            return [(r.i32(), s.name(pkg, r)) for _ in range(s.count(r))]
        if k == 'FieldPathProperty':
            path = [s.name(pkg, r) for _ in range(s.count(r))]
            return (path, r.i32())
        if k == 'ArrayProperty':
            return [s.read(pkg, r, t[1]) for _ in range(s.count(r))]
        if k == 'SetProperty':
            gone = [s.read(pkg, r, t[1]) for _ in range(s.count(r))]
            if gone: raise Undecodable('a set with elements to remove')
            return [s.read(pkg, r, t[1]) for _ in range(s.count(r))]
        if k == 'MapProperty':
            gone = [s.read(pkg, r, t[1]) for _ in range(s.count(r))]
            if gone: raise Undecodable('a map with keys to remove')
            return [(s.read(pkg, r, t[1]), s.read(pkg, r, t[2])) for _ in range(s.count(r))]
        if k == 'StructProperty':
            return s.read_struct_value(pkg, r, t[1])
        raise Undecodable('a %s value' % k)

    def fixed(s, r, f):
        v = struct.unpack_from(f, r.b, r.o); r.o += struct.calcsize(f)
        return v

    def count(s, r):
        n = r.i32()
        if not 0 <= n <= len(r.b) - r.o: raise Undecodable('a count of %d' % n)
        return n

    def soft_path(s, pkg, r):
        """FLinkerLoad::operator<<(FSoftObjectPath&): an index into the package's SoftObjectPathList when it has one,
        else the path itself (FTopLevelAssetPath's package and asset FNames, then the sub-path string)."""
        if not hasattr(pkg, 'soft_path_count'):
            pkg.soft_path_count = (uasset_io.summary(pkg.ua).get('soft_paths') or (0, 0))[0]
        if pkg.soft_path_count: return ('soft', r.i32())
        return (s.name(pkg, r), s.name(pkg, r), r.fstr())

    def text(s, pkg, r):
        """FText (TextHistory.cpp): flags, the history type, then the history: none (an optional culture-invariant
        string), base (namespace, key, source) or a string-table entry (table id, key)."""
        r.u32()
        h = struct.unpack_from('<b', r.b, r.o)[0]; r.o += 1
        if h == -1: return r.fstr() if r.i32() else ''
        if h == 0: return (r.fstr(), r.fstr(), r.fstr())
        if h == 11: return (s.name(pkg, r), r.fstr())
        raise Undecodable('an FText of history %d' % h)

    def read_struct_value(s, pkg, r, ref):
        name = ref if isinstance(ref, str) else None
        if name in NATIVE: return NATIVE[name](s, pkg, r)
        if name in IMMUTABLE:
            return [s.read(pkg, r, p.type) for p in s.struct_schema(ref) for _ in range(p.dim)]
        return s.read_struct(pkg, r, s.struct_schema(ref))


def _niagara_variable(d, pkg, r, data):
    """FNiagaraVariableBase::Serialize (NiagaraModule.cpp 1679-1744): the name, then the type handle as the
    FNiagaraTypeDefinition it stands for (an unversioned struct); an FNiagaraVariable adds its VarData bytes."""
    out = (d.name(pkg, r), d.read_struct_value(pkg, r, 'NiagaraTypeDefinition'))
    if data:
        n = d.count(r)
        out += (r.b[r.o:r.o + n],); r.o += n
    return out


def _per_platform(size):
    def read(d, pkg, r):
        cooked = r.u32()
        v = r.b[r.o:r.o + size]; r.o += size
        if not cooked: raise Undecodable('an uncooked per-platform value')
        return v
    return read


# Structs whose native serializer writes their own layout (UScriptStruct::SerializeItem's UseNativeSerialization).
NATIVE = {
    'GameplayTagContainer': lambda d, pkg, r: [d.name(pkg, r) for _ in range(d.count(r))],   # GameplayTagContainer.cpp 841
    'SoftObjectPath': lambda d, pkg, r: d.soft_path(pkg, r),
    'SoftClassPath': lambda d, pkg, r: d.soft_path(pkg, r),
    'TopLevelAssetPath': lambda d, pkg, r: (d.name(pkg, r), d.name(pkg, r)),
    'PerPlatformInt': _per_platform(4), 'PerPlatformFloat': _per_platform(4), 'PerPlatformBool': _per_platform(4),
    'PerPlatformFrameRate': _per_platform(8),
    'RichCurveKey': lambda d, pkg, r: d.fixed(r, '<3B6f'),                  # RichCurve.cpp 161
    'SimpleCurveKey': lambda d, pkg, r: d.fixed(r, '<2f'),                  # SimpleCurve.cpp 10
    'DeprecateSlateVector2D': lambda d, pkg, r: d.fixed(r, '<2f'),          # SlateVector2.h 441: its FVector2f
    'KeyHandleMap': lambda d, pkg, r: None,     # KeyHandle.cpp 144: written only to the transaction buffer, so nothing
    'NiagaraVariableBase': lambda d, pkg, r: _niagara_variable(d, pkg, r, False),
    'NiagaraVariable': lambda d, pkg, r: _niagara_variable(d, pkg, r, True),
    'NiagaraVariableWithOffset': lambda d, pkg, r: _niagara_variable(d, pkg, r, False) + (r.i32(),),   # ParameterStore.cpp 100
}


def rows(values):
    """Values as the rows Package.tags lists for a tagged package, so a reader of tags takes either: name, type,
    index, size, value (the raw bytes: a number's or object index's as a tag holds them; empty for a zero), bool,
    enum (an enum's name, 'None' for a plain byte), and `decoded`, the value read. A top-level enum's value is its
    integer, where a tag holds its FName; an enum byte reads as a ByteProperty of that enum, as a tag says it.
    No `inner`: whether a native container's enum element is an EnumProperty or a byte, the usmap does not say."""
    out = []
    for v in values:
        k, t = v.type[0], dict(name=v.name, index=v.index, decoded=v.value)
        if k == 'EnumProperty':
            t['type'], t['enum'] = 'ByteProperty' if v.type[1][0] == 'ByteProperty' else k, v.type[2] or 'None'
        else:
            t['type'] = k
            if k == 'ByteProperty': t['enum'] = 'None'
            if k == 'StructProperty': t['struct'] = type_name(v.type)[len('struct '):]
        if k == 'BoolProperty': t['bool'], t['value'] = int(bool(v.value)), b''
        else: t['value'] = v.raw
        t['size'] = len(t['value'])
        out.append(t)
    return out


# ---- the command line

def main():
    import collections
    import invariants
    args, export, stats = [], None, False
    it = iter(sys.argv[1:])
    for a in it:
        if a == '--export': export = next(it)
        elif a == '--stats': stats = True
        else: args.append(a)
    if len(args) < 2: sys.exit(__doc__)
    dec = Decoder(Usmap(args[0]))
    bases = []
    for a in args[1:]:
        if os.path.isdir(a):
            same, why = build_check(a, args[0])
            if not same: print('warning: %s: %s, so values may read under the wrong names' % (a, why), file=sys.stderr)
            invariants.GAME_CONTENT[:] = [a] if a.replace(os.sep, '/').rstrip('/').endswith('/Content') else []
            bases += invariants.packages([a])
        else:
            bases.append(a[:-7] if a.endswith('.uasset') else a)
    counts, why = collections.Counter(), collections.Counter()      # (kind, outcome); the failures' first and last words
    for base in bases:
        pkg = invariants.load(base)
        if not pkg.unversioned_props:
            counts['tagged packages', ''] += 1
            continue
        for i, e in enumerate(pkg.exports):
            kind = pkg.class_of(i + 1)
            if export and e['name'] != export or kind in ('Class', 'Enum', 'UserDefinedEnum', 'Package'): continue
            what = ('struct defaults' if kind == 'UserDefinedStruct' else 'class default objects'
                    if e['name'].startswith('Default__') else 'component templates'
                    if e['name'].endswith('_GEN_VARIABLE') else 'other objects')
            try:
                if kind == 'UserDefinedStruct':
                    v = dec.struct_defaults(pkg, i, pkg.struct(i).defaults_at)
                elif pkg.is_struct(i):
                    continue
                else:
                    v = dec.checked(pkg, i)
            except Undecodable as x:
                counts[what, 'undecodable'] += 1
                path = str(x).split(': ')
                why['%s: %s ... %s' % (what, path[0], path[-1][:50])] += 1
                if not stats: print('%s: undecodable: %s' % (pkg.path(i + 1), x))
                continue
            counts[what, 'decoded'] += 1
            if not stats:
                print('%s (%s)' % (pkg.path(i + 1), kind))
                for x in v: print('  %r' % x)
        if stats: invariants._LOADED.clear(); dec._schemas.clear()
    if stats:
        for what in sorted(set(w for w, _ in counts) - {'tagged packages'}):
            ok, bad = counts[what, 'decoded'], counts[what, 'undecodable']
            print('%s: %d decoded, %d undecodable' % (what, ok, bad))
        print('tagged packages: %d' % counts['tagged packages', ''])
        for w, n in why.most_common(25): print('  %5d  %s' % (n, w))


if __name__ == '__main__':
    main()

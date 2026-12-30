"""Explicit offline dynamic-command host for scoped LEAN method translation.

Reflects only registered public fields/properties. Owns an ASCII identifier
case-insensitive dictionary boundary, plain JSON values and passive command
construction. Never invokes a command, broker or order path.
"""
from types import SimpleNamespace as R
from enum import IntFlag
from pathlib import Path
import sys, json
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"port"))
from third_party.lean.structured import runtime as rt
from third_party.lean.structured import common_5 as cm
if __package__:
    from .staged import cs_502eee25324a_2__storage as new_storage
    from .staged import cs_a5581e774ad9_5_TryGetCallbackCommand as callback
else:
    from staged import cs_502eee25324a_2__storage as new_storage
    from staged import cs_a5581e774ad9_5_TryGetCallbackCommand as callback


class UnsupportedKey(ValueError):
    pass


class AsciiInsensitiveStorage:
    """Retain first spelling and insertion order on case-insensitive update.

    Explicit subset: printable ASCII identifiers. No claim of general CLR
    invariant-culture equality (Unicode normalization/ignorable controls).
    """
    @staticmethod
    def _key(k):
        if (not isinstance(k, str) or not k.isascii() and k != ''
                or any(not (' ' <= ch <= '~') for ch in k)):
            raise UnsupportedKey("unsupported dictionary key outside printable ASCII")
        return k.lower()

    def __init__(self):
        self._data = {}

    def __setitem__(self, k, v):
        normalized = self._key(k)
        spelling = self._data[normalized][0] if normalized in self._data else k
        self._data[normalized] = (spelling, v)

    def __getitem__(self, k):
        return self._data[self._key(k)][1]

    def TryGetValue(self, k):
        p = self._data.get(self._key(k))
        return (p is not None, p[1] if p is not None else None)

    @property
    def Keys(self):
        return rt.Seq(k for k, _ in self._data.values())

    def items(self):
        return self._data.values()

    def __len__(self):
        return len(self._data)


class Token:
    def __init__(self,value):
        self.Value=value
        self.ToObject=TypedObject(value)

    def ToString(self):
        if self.Value is None:return ''
        if isinstance(self.Value,str):return self.Value
        if isinstance(self.Value,bool): return str(self.Value)
        if isinstance(self.Value,(dict,list)):return json.dumps(self.Value,indent=2,ensure_ascii=False)
        return str(self.Value)


class TypedObject:
    def __init__(self,value):self.value=value
    def __getitem__(self,target):
        return lambda:target(self.value)


class JArray(Token):
    pass


class JObject(Token):
    @classmethod
    def Parse(cls,payload):
        result=json.loads(payload)
        if not isinstance(result,dict):raise ValueError('callback payload must be JSON object')
        return cls(result)

    def __iter__(self):
        return iter(R(Key=k,Value=Token(v) if v is not None else None) for k,v in self.Value.items())


class BindingFlags(IntFlag):
    Public=1
    Instance=2


class MemberTypes(IntFlag):
    Field=1
    Property=2


class MemberInfo:
    def __init__(self,name,member_type):
        self.Name=name
        self.MemberType=member_type

    def GetValue(self,value,*_):
        return getattr(value,self.Name)


class Command:
    """Passive command only. Run is deliberately disabled."""
    _public_fields=()
    _public_properties=()
    BindingFlags=BindingFlags
    MemberTypes=MemberTypes
    CaseInsensitiveStorage=AsciiInsensitiveStorage
    JObject=JObject
    JArray=JArray

    def __init__(self,payload=None,*,offline=False,serializer=None):
        if offline is not True:raise PermissionError('offline=True required')
        self.PayloadData=payload
        self.JsonConvert=R(SerializeObject=serializer or self._serialize)
        self.StringComparer=R(InvariantCultureIgnoreCase=object())
        # Preserve original two metadata initializer bodies.
        self.SetPropertyMethodInfo=cm.cs_502eee25324a_0_SetPropertyMethodInfo(self)
        self.GetPropertyMethodInfo=cm.cs_502eee25324a_1_GetPropertyMethodInfo(self)
        self._storage=new_storage(self)

    @property
    def Command(self):
        # Runtime typeof(ctx, 'Command') resolves this declared type boundary.
        return Command

    @property
    def SerializableDynamicMetaObject(self):return SerializableDynamicMetaObject

    def GetType(self):
        return Command if type(self) is Command else TypeProxy(type(self))

    @classmethod
    def GetMethod(cls,name):
        if name not in ('SetProperty','GetProperty'):raise LookupError(name)
        return R(Name=name)

    @classmethod
    def _get_member(cls,name,kind):
        names=cls._public_properties if kind==MemberTypes.Property else cls._public_fields
        return MemberInfo(name,kind) if name in names else None

    @classmethod
    def GetField(cls,name,flags=None):return cls._get_member(name,MemberTypes.Field)

    @classmethod
    def GetMembers(cls,flags=None):
        return rt.Seq(MemberInfo(n,MemberTypes.Field) for n in cls._public_fields).Concat(
            MemberInfo(n,MemberTypes.Property) for n in cls._public_properties)

    def GetMetaObject(self,parameter):
        return cm.cs_502eee25324a_3_GetMetaObject(self,parameter)

    def SetProperty(self,name,value):
        return cm.cs_502eee25324a_4_SetProperty(self,name,value)

    def GetProperty(self,name):
        return cm.cs_502eee25324a_5_GetProperty(self,name)

    def ToString(self):
        return cm.cs_502eee25324a_7_ToString(self)

    @classmethod
    def _serialize(cls,command):
        result={name:getattr(command,name) for name in (*command._public_fields,*command._public_properties)}
        result.update(command._storage.items())
        return json.dumps(result,sort_keys=False,allow_nan=False,ensure_ascii=False)

    def Run(self,*args,**kwargs):
        raise PermissionError('command execution prohibited in offline host')


class TypeProxy:
    def __init__(self,cls):self.cls=cls
    def GetProperty(self,name,flags):return self.cls._get_member(name,MemberTypes.Property)
    def GetField(self,name,flags):return self.cls._get_member(name,MemberTypes.Field)
    def GetMembers(self,flags):return self.cls.GetMembers(flags)


class SerializableDynamicMetaObject:
    Command=Command
    BindingFlags=BindingFlags
    MemberTypes=MemberTypes

    def __init__(self,expression,value,set_method,get_method):
        cm.cs_502eee25324a_8_SerializableDynamicMetaObject(self,expression,value,set_method,get_method)

    def Base(self,expression,value,set_method,get_method):
        self.Expression,self.Value,self.Set,self.Get=expression,value,set_method,get_method

    def GetDynamicMemberNames(self):
        return cm.cs_502eee25324a_9_GetDynamicMemberNames(self)


class CallbackCommand:
    def Run(self,*args,**kwargs):raise PermissionError('command execution prohibited in offline host')


class CallbackHost:
    CaseInsensitiveStorage=AsciiInsensitiveStorage
    CallbackCommand=CallbackCommand
    StringComparer=R(InvariantCultureIgnoreCase=object())
    def __init__(self,*,offline=False,parser=JObject):
        if offline is not True:raise PermissionError('offline=True required')
        self.JObject=parser
        self.errors=[]
        self.Log=R(Error=lambda e,msg:self.errors.append('E:'+str(e)+':'+msg))

    def parse(self,payload):
        return callback(self,payload)

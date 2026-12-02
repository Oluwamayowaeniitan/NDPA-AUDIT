"""Public-only entitlement verification and identity proof. Author: Oluwamayowa.
No signing secrets or owner-private license server keys are included here.
"""
import base64
import json
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding,PublicFormat


def b64(data):return base64.urlsafe_b64encode(data).decode('ascii').rstrip('=')
def unb64(text):return base64.urlsafe_b64decode(text+'='*(-len(text)%4))
def canonical(obj):return json.dumps(obj,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode('ascii')
def public_b64(private):return b64(private.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw))

def inspect(token,public_key):
    try:
        if not isinstance(token,str) or len(token)>8000:raise ValueError('Invalid token')
        value,signature=token.split('.')
        Ed25519PublicKey.from_public_bytes(unb64(public_key)).verify(unb64(signature),value.encode('ascii'))
        result=json.loads(unb64(value))
        if not isinstance(result,dict):raise ValueError('Invalid token payload')
        return result
    except Exception as exc:raise ValueError('Invalid or forged entitlement') from exc

def proof(private,action,installation_id,timestamp,nonce):
    data={'action':action,'installation_id':installation_id,'timestamp':timestamp,'nonce':nonce}
    return b64(private.sign(canonical(data)))

"""Publish verified Debrid files under a dedicated local hash directory.

Linux directory descriptors and no-follow opens prevent provider paths from
escaping through symlinks. No existing file is overwritten.
"""
import hashlib
import json
import os
import re
import shutil
import stat
import uuid

import debrid_manifest
import debrid_transfer
try:
    import fcntl
except ImportError:
    fcntl=None


class StorageError(Exception):
    pass


def _digest(fd):
    os.lseek(fd,0,os.SEEK_SET)
    digest=hashlib.sha256()
    while True:
        block=os.read(fd,1024*1024)
        if not block: return digest.digest()
        digest.update(block)


def store(root,info_hash,path,expected_size,fetch,stop=None,resume_key=None):
    if not isinstance(info_hash,str) or not re.fullmatch('[0-9a-f]{40}',info_hash):
        raise ValueError('invalid hash')
    path=debrid_manifest.safe_path('/'+path)
    if type(expected_size) is not int or not 0<=expected_size<2**63:
        raise ValueError('invalid expected size')
    gid_text=os.environ.get('TGARR_ARR_GID','1000')
    if not gid_text.isdigit() or int(gid_text)>=2**31: raise ValueError('invalid media group')
    gid=int(gid_text)
    flags=os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    if resume_key is not None and (not isinstance(resume_key,str) or not re.fullmatch('[0-9a-f]{64}',resume_key)):
        raise ValueError('invalid resume identity')
    if resume_key is not None and fcntl is None: raise StorageError('resume unavailable')
    dirs=[]; temporary=None; metadata=None; retain=False; owns_partial=False; lock_fd=None
    try:
        # root is an existing administrator-configured directory.
        current=os.open(root,flags); dirs.append(current)
        os.fchmod(current,stat.S_IMODE(os.fstat(current).st_mode)|0o011)
        components=['tgarr','debrid-'+info_hash]+path.split('/')[:-1]
        for component in components:
            try: os.mkdir(component,0o750,dir_fd=current)
            except FileExistsError: pass
            current=os.open(component,flags,dir_fd=current); dirs.append(current)
            info=os.fstat(current)
            if info.st_gid!=gid: os.fchown(current,-1,gid)
            os.fchmod(current,stat.S_IMODE(info.st_mode)|0o075)
        name=path.split('/')[-1]
        if resume_key is None:
            temporary='.tgarr-'+uuid.uuid4().hex+'.part'
            fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o640,dir_fd=current)
            owns_partial=True
            offset=0; validator=None
        else:
            stem='.tgarr-'+hashlib.sha256(name.encode('utf8')).hexdigest()[:32]
            temporary=stem+'.part'; metadata=temporary+'.meta'
            lock_fd=os.open(stem+'.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600,dir_fd=current)
            lock_info=os.fstat(lock_fd)
            if not stat.S_ISREG(lock_info.st_mode) or lock_info.st_nlink!=1:
                raise StorageError('invalid partial lock')
            try: fcntl.flock(lock_fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except OSError: raise StorageError('partial file is in use') from None
            fd=os.open(temporary,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600,dir_fd=current)
            info=os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                os.close(fd); raise StorageError('invalid partial file')
            if info.st_nlink!=1:
                # A crash after publication can leave the partial hard-linked
                # to the final file. Never truncate that inode: detach only
                # when it is exactly the final file, then verify via re-download.
                same=False
                try:
                    final_fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=current)
                    try:
                        final_stat=os.fstat(final_fd)
                        same=(info.st_nlink==2 and stat.S_ISREG(final_stat.st_mode)
                              and (info.st_dev,info.st_ino)==(final_stat.st_dev,final_stat.st_ino))
                    finally: os.close(final_fd)
                except FileNotFoundError: pass
                os.close(fd)
                if not same: raise StorageError('invalid partial file')
                os.unlink(temporary,dir_fd=current)
                try: os.unlink(metadata,dir_fd=current)
                except FileNotFoundError: pass
                fd=os.open(temporary,os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=current)
                info=os.fstat(fd)
            owns_partial=True
            offset=info.st_size; validator=None
            try:
                meta_fd=os.open(metadata,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=current)
                with os.fdopen(meta_fd,'rb') as saved:
                    meta_stat=os.fstat(saved.fileno())
                    if stat.S_ISREG(meta_stat.st_mode) and meta_stat.st_nlink==1:
                        saved_meta=json.loads(saved.read(1025))
                        if (saved_meta.get('identity')==resume_key and saved_meta.get('size')==expected_size
                                and debrid_transfer.strong_etag(saved_meta.get('etag'))
                                and isinstance(saved_meta.get('digest'),str)
                                and re.fullmatch('[0-9a-f]{64}',saved_meta['digest'])
                                and _digest(fd).hex()==saved_meta['digest']):
                            validator=saved_meta['etag']
            except (FileNotFoundError,ValueError,UnicodeError,AttributeError,TypeError): pass
            if not validator or not 0<offset<expected_size:
                offset=0; validator=None; os.ftruncate(fd,0)
            os.lseek(fd,offset,os.SEEK_SET)
        with os.fdopen(fd,'r+b' if resume_key is not None else 'wb',buffering=0) as output:
            info=os.fstat(output.fileno())
            if info.st_gid!=gid: os.fchown(output.fileno(),-1,gid)
            os.fchmod(output.fileno(),stat.S_IMODE(info.st_mode)|0o044)
            if resume_key is not None:
                current_etag=[validator]
                def write_metadata(etag,digest):
                    nonlocal retain
                    if not debrid_transfer.strong_etag(etag):
                        retain=False
                        try: os.unlink(metadata,dir_fd=current)
                        except FileNotFoundError: pass
                        return
                    record=json.dumps({'identity':resume_key,'size':expected_size,'etag':etag,'digest':digest},separators=(',',':')).encode()
                    meta_tmp=metadata+'.'+uuid.uuid4().hex+'.tmp'
                    try:
                        meta_out=os.open(meta_tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=current)
                        with os.fdopen(meta_out,'wb') as f:
                            f.write(record); f.flush(); os.fsync(f.fileno())
                        os.replace(meta_tmp,metadata,src_dir_fd=current,dst_dir_fd=current)
                        os.fsync(current); retain=bool(digest)
                    finally:
                        try: os.unlink(meta_tmp,dir_fd=current)
                        except FileNotFoundError: pass
                def save_validator(etag):
                    current_etag[0]=debrid_transfer.strong_etag(etag)
                    # Invalidate the old digest before appending. A crash while
                    # writing cannot make an unchecked partial look durable.
                    write_metadata(current_etag[0],None)
                retain=bool(validator)
                try:
                    count=fetch(output,offset=offset,validator=validator,on_validator=save_validator)
                except BaseException:
                    size=os.fstat(output.fileno()).st_size
                    if current_etag[0] and 0<size<expected_size:
                        output.flush(); os.fsync(output.fileno())
                        digest=_digest(output.fileno()).hex()
                        write_metadata(current_etag[0],digest)
                    raise
            else:
                count=fetch(output)
            output.flush()
            if count!=expected_size or os.fstat(output.fileno()).st_size!=expected_size:
                raise StorageError('download size mismatch')
            os.fsync(output.fileno())
        if stop is not None and stop.is_set(): raise StorageError('download stopped')
        try:
            os.link(temporary,name,src_dir_fd=current,dst_dir_fd=current,follow_symlinks=False)
        except FileExistsError:
            # A crash can occur after publication but before the job is saved.
            # Re-download and compare before adopting the pre-existing file.
            old=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=current)
            try:
                new=os.open(temporary,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=current)
                try:
                    info=os.fstat(old)
                    if not stat.S_ISREG(info.st_mode) or info.st_size!=expected_size or _digest(old)!=_digest(new):
                        raise StorageError('existing file differs')
                finally: os.close(new)
            finally:
                os.close(old)
        os.fsync(current)
        retain=False
        return os.path.join(root,*components,name)
    except OSError:
        raise StorageError('local storage operation failed') from None
    finally:
        if temporary is not None and dirs and owns_partial and not retain:
            try: os.unlink(temporary,dir_fd=dirs[-1])
            except FileNotFoundError: pass
            if metadata is not None:
                try: os.unlink(metadata,dir_fd=dirs[-1])
                except FileNotFoundError: pass
        if lock_fd is not None: os.close(lock_fd)
        for fd in reversed(dirs): os.close(fd)


def remove(root,info_hash):
    """Remove only this job's local staging directory, without following links."""
    if not isinstance(info_hash,str) or not re.fullmatch('[0-9a-f]{40}',info_hash):
        raise ValueError('invalid hash')
    flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW
    root_fd=tgarr_fd=None
    try:
        root_fd=os.open(root,flags)
        try: tgarr_fd=os.open('tgarr',flags,dir_fd=root_fd)
        except FileNotFoundError: return
        try: shutil.rmtree('debrid-'+info_hash,dir_fd=tgarr_fd)
        except FileNotFoundError: pass
    except OSError:
        raise StorageError('local cleanup failed') from None
    finally:
        if tgarr_fd is not None: os.close(tgarr_fd)
        if root_fd is not None: os.close(root_fd)

"""Darwin dyld queries and image notifications for the fixed guest image set."""

from unicorn.arm64_const import UC_ARM64_REG_LR as LR

from image import require

FUNCTIONS = {
    'getsectiondata', 'getsectbynamefromheader_64', '_dyld_image_count', '_dyld_get_image_header', '_dyld_get_image_name', '_dyld_get_image_vmaddr_slide',
    '_dyld_register_func_for_add_image', '_dyld_register_func_for_remove_image', 'lab_image_added',
}


def call(system, name, a, b=0, c=0, d=0):
    vm = system.vm
    images = getattr(vm.image, 'images', (vm.image,))
    if name == 'getsectiondata':
        image = next((candidate for candidate in images if candidate.base == a), None)
        section = image.sections.get((vm.text(b), vm.text(c))) if image else None
        if d:
            system.put(d, 'Q', section[1] if section else 0)
        return section[0] if section else 0
    if name == 'getsectbynamefromheader_64':
        image = next((candidate for candidate in images if candidate.base == a), None)
        if not image:
            return 0
        offset = image.section_offsets.get((vm.text(b), vm.text(c)))
        return a + offset if offset else 0
    if name == '_dyld_image_count':
        return len(images)
    if name.startswith('_dyld_get_image_'):
        i = a & 0xffffffff
        if i >= len(images):
            return 0
        image = images[i]
        if name == '_dyld_get_image_header':
            return image.base
        if name == '_dyld_get_image_vmaddr_slide':
            return getattr(image, 'load_slide', 0)
        if i not in system.image_names:
            # Only virtual bundle paths or Mach-O install names. Never
            # expose a Windows directory for user-supplied dependencies.
            path = (getattr(system, 'image_paths', {}).get(image, image.install_name)
                    if i else system.executable)
            system.image_names[i] = vm.bytes(path.encode() + bytes(1))
        return system.image_names[i]

    thread = system.threads.current
    if name == 'lab_image_added':
        require(thread.image_callbacks, 'unexpected image continuation')
        fn, i, lr = thread.image_callbacks.pop()
    else:
        require(a and not a % 4 and any(s.prot & 4 and s.address <= a < s.address + s.filesz
                                       for s in vm.image.segments), 'invalid image callback')
        # All images are mapped before running constructors. dlopen only
        # takes references to existing images and dlclose cannot unmap one.
        if name == '_dyld_register_func_for_remove_image':
            return 0
        require(len(thread.image_callbacks) < 32, 'nested image callback limit')
        fn, i, lr = a, 0, vm.uc.reg_read(LR)
    if i == len(images):
        vm.uc.reg_write(LR, lr)
        return 0
    image = images[i]
    thread.image_callbacks.append((fn, i+1, lr))
    vm.uc.reg_write(LR, system.symbols['_lab_image_added'])
    return vm.branch(fn, image.base, getattr(image, 'load_slide', 0))

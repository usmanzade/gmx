package com.usmanzade.gmx;

import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.lang.reflect.Modifier;

final class TargetResolver {

    private final ClassLoader loader;
    private Class<?> inspected;
    private Method[] inspectedMethods;

    TargetResolver(ClassLoader loader) {
        this.loader = loader;
    }

    Method resolve(Target target) throws NoSuchMethodException {
        StringBuilder reasons = new StringBuilder();
        for (String[] variant : target.variants) {
            try {
                return resolve(target, variant[0], variant[1]);
            } catch (NoSuchMethodException e) {
                if (reasons.length() > 0) reasons.append("; ");
                reasons.append(e.getMessage());
            }
        }
        throw new NoSuchMethodException(reasons.toString());
    }

    private Method resolve(Target target, String className, String name) throws NoSuchMethodException {
        String where = className + "#" + name;
        Class<?> owner;
        try {
            owner = Class.forName(className, false, loader);
        } catch (Throwable e) {
            throw new NoSuchMethodException(where + ": class not found");
        }

        Method method;
        boolean marked;
        try {
            method = findMethod(owner, name, target);
            marked = method == null || target.marker == null || hasFieldOfType(owner, target.marker);
        } catch (Throwable e) {
            throw new NoSuchMethodException(where + ": cannot inspect class");
        }
        if (method == null) {
            throw new NoSuchMethodException(where + ": no method with this exact signature");
        }
        if (!marked) {
            throw new NoSuchMethodException(where + ": structural marker missing");
        }
        return method;
    }

    private Method findMethod(Class<?> owner, String name, Target target) {
        if (owner != inspected) {
            inspectedMethods = owner.getDeclaredMethods();
            inspected = owner;
        }
        for (Method method : inspectedMethods) {
            if (method.getName().equals(name) && hasSignature(method, target)) {
                return method;
            }
        }
        return null;
    }

    private static boolean hasSignature(Method method, Target target) {
        return (!target.nativeMethod || Modifier.isNative(method.getModifiers()))
                && (target.returnType == null || method.getReturnType().getName().equals(target.returnType))
                && hasParameters(method.getParameterTypes(), target.params);
    }

    private static boolean hasParameters(Class<?>[] actual, String[] expected) {
        if (actual.length != expected.length) return false;
        for (int i = 0; i < actual.length; i++) {
            if (!actual[i].getName().equals(expected[i])) return false;
        }
        return true;
    }

    private static boolean hasFieldOfType(Class<?> owner, String typeName) {
        for (Field field : owner.getDeclaredFields()) {
            if (field.getType().getName().equals(typeName)) return true;
        }
        return false;
    }
}

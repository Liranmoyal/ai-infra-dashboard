{{/* Image reference from (list $ .Values.images.<key>): global.imageRegistry replaces the registry host
     (REG/<path without the source registry>, as install.sh --registry and oc-mirror); tag and digest stay. */}}
{{- define "aid.image" -}}
{{- $root := index . 0 }}{{- $img := index . 1 }}
{{- $repo := $img.repository }}
{{- with $root.Values.global.imageRegistry }}{{- $repo = printf "%s/%s" (trimSuffix "/" .) (regexReplaceAll "^[^/]+/" $repo "") }}{{- end }}
{{- $repo }}{{- with $img.tag }}:{{ . }}{{- end }}{{- with $img.digest }}@{{ . }}{{- end }}
{{- end }}

switchblade_sha256() {
  # Arch ships Digest::SHA with Perl but packages the shasum CLI separately.
  perl -MDigest::SHA -e 'print Digest::SHA->new(256)->addfile(\*STDIN)->hexdigest' < "$1"
}
